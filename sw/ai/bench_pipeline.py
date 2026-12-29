"""Compare the full pipeline, channel-split GEMVs or row-split prefill on RTL."""
import argparse
import filecmp
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from infer import BUILD, RTL, SIM
from profile_sm import profile


# Change one feature at a time, then compare overlap with and without
# the optional FFN channel cache on the same image and prompt.
STAGES = {
    "split": ("split_post", "serial_attention"),
    "joined": ("serial_attention",),
    "cached": ("cache_ffn", "serial_attention"),
    "overlap": ("cache_ffn",),
    "pipeline": (),
}


def run(args):
    preset, *ids = (args.model/"request.txt").read_text().split()
    if args.decode or args.sweep:
        ids = ids[:1]
    if args.sweep and args.tokens < 2:
        raise ValueError("GEMV tuning needs at least one decode step")
    if (args.prefill or args.stages) and len(ids) < 16:
        raise ValueError("row-split prefill requires at least 16 prompt IDs")
    if preset != "v1" or not ids or not 1 <= args.tokens <= 129-len(ids):
        raise ValueError("expected a v1 fixture and a valid generation length")
    root = Path(tempfile.mkdtemp(prefix="pipeline-", dir=BUILD))
    print(root, flush=True)
    if args.sweep:
        sweep(args, root, ids)
        return
    if args.stages:
        for name, markers in STAGES.items():
            trial(args, root/name, ids, "pipeline", markers=markers)
        return root
    baseline = "serial_gemv" if args.decode else "serial_prefill" if args.prefill else "batch"
    for mode in (baseline, "pipeline"):
        trial(args, root/mode, ids, mode)
    return root


def trial(args, d, ids, mode, cuts=None, markers=()):
    d.mkdir()
    (d/mode).touch()
    for marker in markers:
        (d/marker).touch()
    if mode.startswith("serial_"):
        (d/"pipeline").touch()
    if cuts:
        (d/"gemv_cuts.txt").write_text(" ".join(map(str, cuts))+"\n")
    (d/"weights.f32").symlink_to((args.model/"weights.f32").resolve())
    shutil.copyfile(BUILD/"sm.bin", d/"sm.bin")
    (d/"sm-request.txt").write_text(f"v1 {args.tokens} @history +columns " + " ".join(ids) + "\n")
    command = [args.rtl, "--tinygpt-sm", d, "--max-cycles", "100000000",
               "--perf-log", d/"perf.log"]
    if not args.verify:
        command.append("--no-check")
    print(f"Running {d.name}", flush=True)
    with (d/"run.log").open("w") as log:
        subprocess.run(command, stdout=log, check=True)


def sweep(args, root, ids):
    """Vary one projection at a time. Never infer a combined speedup."""
    base = root/"default"
    samples = {}

    def measure(d, cuts=None):
        if args is not None:
            trial(args, d, ids, "pipeline", cuts)
        stats = profile(d)
        actual = stats["gemv_cuts"]
        if not actual or (cuts and actual != cuts):
            raise ValueError("backend did not apply GEMV cuts")
        if stats["decode_mean_cycles"] is None:
            raise ValueError("missing decode step")
        if d != base:
            check_files(base, d)
        if (d/"device/results.i32").exists():
            subprocess.run([SIM, "check", d], check=True)
        samples[d.name] = stats
        print(actual, "decode cycles", stats["decode_mean_cycles"], flush=True)
        return actual

    original = measure(base)
    for i, limit in enumerate((384, 512, 1024)):
        for delta in (-64, 64):
            cuts = original.copy()
            cuts[i] += delta
            if 0 < cuts[i] < limit:
                measure(root/("-".join(map(str, cuts))), cuts)
    (root/"summary.json").write_text(json.dumps(samples, indent=2)+"\n")
    best = min(samples, key=lambda key: samples[key]["decode_mean_cycles"])
    print("Best measured cuts", samples[best]["gemv_cuts"], flush=True)


def check_files(before, after):
    files = ["sm.bin", "weights.f32", "sm-request.txt", "device/ids.txt", "device/logits.f32"]
    for name in ("sampling.txt", "display.bin", "device/results.i32", "device/hidden.f32", "device/kv.f32"):
        if (before/name).exists() or (after/name).exists():
            files.append(name)
    for name in files:
        if not filecmp.cmp(before/name, after/name, shallow=False):
            raise ValueError(f"{before.name} and {after.name} differ in {name}")
    return "device/results.i32" in files


def matrix_work(stats):
    return (stats["logical_projections"],
            sum(p["read_B"] for p in stats["gemm_ports"].values()) - stats["extra_activation_read_B"],
            sum(p["write_B"] for p in stats["gemm_ports"].values()))


def compare_stages(root):
    samples = {}
    print(f"{'stage':10} {'prefill':>12} {'change':>9} {'SM':>5} {'CP write B':>11} "
          f"{'SM read B':>13} {'overlap':>11} {'waits':>6}")
    for name, markers in STAGES.items():
        d = root/name
        stats = profile(d)
        expected = dict(joined_post="split_post" not in markers, cached_ffn="cache_ffn" in markers,
                        overlap_attention="serial_attention" not in markers)
        if stats["prefill_row_pairs"] != 12 or stats["prefill_schedule"] != expected:
            raise ValueError(f"incorrect prefill schedule at {name}")
        if stats["cp_write_B"] is None:
            raise ValueError(f"missing CP traffic counters at {name}")
        if not samples:
            baseline = stats
            delta = 0
        else:
            check_files(root/"split", d)
            if (matrix_work(stats) != matrix_work(baseline) or
                    stats["gemm_commands"] != baseline["gemm_commands"] or
                    stats["gemv_cuts"] != baseline["gemv_cuts"]):
                raise ValueError(f"matrix workload changed at {name}")
            delta = stats["prefill_cycles"]/previous - 1
        if (d/"device/results.i32").exists():
            subprocess.run([SIM, "check", d], check=True)
        previous = stats["prefill_cycles"]
        samples[name] = stats
        print(f"{name:10} {previous:12,} {delta:+9.2%} {stats['sm_launches']:5} {stats['cp_write_B']:11,} "
              f"{stats['sm_read_B']:13,} {stats['schedule_counters']['sm_gemm']:11,} {stats['compute_waits']:6}")
    (root/"summary.json").write_text(json.dumps(samples, indent=2)+"\n")


def compare(root):
    if (root/"split").is_dir():
        compare_stages(root)
        return
    if (root/"default").is_dir():
        sweep(None, root, None)
        return
    labels = [name for name in ("serial_gemv", "serial_prefill", "batch") if (root/name).is_dir()]
    if len(labels) != 1:
        raise ValueError(f"expected one baseline in {root}")
    label = labels[0]
    before, after = root/label, root/"pipeline"
    if (not (before/label).is_file() or (before/"pipeline").exists() != label.startswith("serial_")
            or not (after/"pipeline").is_file() or (after/"serial_gemv").exists()
            or (after/"serial_prefill").exists()):
        raise ValueError(f"expected {label} and pipeline runs")
    if check_files(before, after):
        for d in (before, after):
            subprocess.run([SIM, "check", d], check=True)
    a, b = profile(before), profile(after)
    if label != "serial_gemv" and a["gemv_cuts"] and a["gemv_cuts"] != b["gemv_cuts"]:
        raise ValueError("GEMV cuts changed during comparison")
    if label == "serial_gemv" and (not b["gemv_splits"] or a["gemv_splits"] or
                                   a["sm_launches"] != b["sm_launches"]):
        raise ValueError("expected GEMV splits with unchanged SM launches")
    if label == "serial_prefill":
        flags = b["prefill_schedule"]
        extra = (0 if flags["joined_post"] else 12) + 8*flags["overlap_attention"]
        if (a["prefill_row_pairs"] or b["prefill_row_pairs"] != 12 or
                a["gemv_splits"] != b["gemv_splits"] or b["gemm_commands"] != a["gemm_commands"]+12 or
                b["sm_launches"] != a["sm_launches"]+extra):
            raise ValueError("unexpected prefill command counts")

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
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--decode", action="store_true", help="use one prompt ID and toggle only GEMV splitting")
    mode.add_argument("--prefill", action="store_true", help="toggle only row-split prefill")
    mode.add_argument("--stages", action="store_true", help="measure each prefill optimization in order")
    mode.add_argument("--sweep", action="store_true", help="test adjacent 64-channel GEMV cuts")
    parser.add_argument("--verify", action="store_true", help="include diagnostic readback in both runs")
    mode.add_argument("--report", type=Path, help="recheck an existing comparison without running RTL")
    options = parser.parse_args()
    if options.tokens is None:
        options.tokens = 2 if options.decode or options.sweep else 1 if options.prefill or options.stages else 16
    root = options.report or run(options)
    if root:
        compare(root)
