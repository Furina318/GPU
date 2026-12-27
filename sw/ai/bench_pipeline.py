"""Compare the full pipeline or isolate channel-split GEMVs on RTL."""
import argparse
import filecmp
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from infer import BUILD, RTL, SIM
from profile_sm import profile


def run(args):
    preset, *ids = (args.model/"request.txt").read_text().split()
    if args.decode:
        ids = ids[:1]
    if preset != "v1" or not ids or not 1 <= args.tokens <= 129-len(ids):
        raise ValueError("expected a v1 fixture and a valid generation length")
    root = Path(tempfile.mkdtemp(prefix="pipeline-", dir=BUILD))
    print(root, flush=True)
    for mode in ("serial_gemv" if args.decode else "batch", "pipeline"):
        d = root/mode
        d.mkdir()
        (d/mode).touch()
        if mode == "serial_gemv":
            (d/"pipeline").touch()
        (d/"weights.f32").symlink_to((args.model/"weights.f32").resolve())
        shutil.copyfile(BUILD/"sm.bin", d/"sm.bin")
        (d/"sm-request.txt").write_text(f"v1 {args.tokens} @history +columns " + " ".join(ids) + "\n")
        command = [args.rtl, "--tinygpt-sm", d, "--max-cycles", "100000000",
                   "--perf-log", d/"perf.log"]
        if not args.verify:
            command.append("--no-check")
        print(f"Running {mode}", flush=True)
        with (d/"run.log").open("w") as log:
            subprocess.run(command, stdout=log, check=True)
    return root


def compare(root):
    label = "serial_gemv" if (root/"serial_gemv").is_dir() else "batch"
    before, after = root/label, root/"pipeline"
    if (not (before/label).is_file() or (before/"pipeline").exists() != (label == "serial_gemv")
            or not (after/"pipeline").is_file() or (after/"serial_gemv").exists()):
        raise ValueError(f"expected {label} and pipeline runs")
    files = ["sm.bin", "weights.f32", "sm-request.txt", "device/ids.txt", "device/logits.f32"]
    for name in ("sampling.txt", "display.bin", "device/results.i32", "device/hidden.f32", "device/kv.f32"):
        if (before/name).exists() or (after/name).exists():
            files.append(name)
    for name in files:
        if not filecmp.cmp(before/name, after/name, shallow=False):
            raise ValueError(f"{label} and pipeline differ in {name}")
    if "device/results.i32" in files:
        for d in (before, after):
            subprocess.run([SIM, "check", d], check=True)
    a, b = profile(before), profile(after)
    if label == "serial_gemv" and (not b["gemv_splits"] or a["gemv_splits"] or
                                   a["sm_launches"] != b["sm_launches"]):
        raise ValueError("expected GEMV splits with unchanged SM launches")

    def matrix_work(stats):
        return (stats["logical_projections"],
                sum(p["read_B"] for p in stats["gemm_ports"].values()) - stats["extra_activation_read_B"],
                sum(p["write_B"] for p in stats["gemm_ports"].values()))

    if matrix_work(a) != matrix_work(b):
        raise ValueError("matrix workload changed")
    keys = ["total_cycles", "prefill_cycles", "decode_mean_cycles", "sm_launches",
            "compute_waits", "gemm_commands"]
    print(f"{'metric':22} {label:>14} {'pipeline':>14} {'change':>10}")
    for key in keys:
        if a[key] is not None:
            print(f"{key:22} {a[key]:14,.1f} {b[key]:14,.1f} {b[key]/a[key]-1:+10.2%}")
    print("SM/GEMM overlap cycles", a["schedule_counters"]["sm_gemm"], "->", b["schedule_counters"]["sm_gemm"])
    print("SM0 barrier warp cycles", a["sm_counters"]["SM0"]["barrier"], "->", b["sm_counters"]["SM0"]["barrier"])
    print("Extra GEMV activation bytes", b["extra_activation_read_B"])
    (root/"summary.json").write_text(json.dumps({label: a, "pipeline": b}, indent=2)+"\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, default=BUILD/"run/prompt0")
    parser.add_argument("--rtl", type=Path, default=RTL)
    parser.add_argument("--tokens", type=int)
    parser.add_argument("--decode", action="store_true", help="use one prompt ID and toggle only GEMV splitting")
    parser.add_argument("--verify", action="store_true", help="include diagnostic readback in both runs")
    parser.add_argument("--report", type=Path, help="recheck an existing comparison without running RTL")
    options = parser.parse_args()
    if options.tokens is None:
        options.tokens = 2 if options.decode else 16
    compare(options.report or run(options))
