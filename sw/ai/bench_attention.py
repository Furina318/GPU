"""Compare attention schedules with identical weights, requests and SM code."""
import argparse
import csv
from pathlib import Path
import shutil
import subprocess
import tempfile

from infer import BUILD, RTL, SIM
from profile_sm import ATTENTION_MODES, profile


def run(preset):
    parent = BUILD / "attention"
    parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix=preset+"-", dir=parent))
    print(root, flush=True)
    # The v1 case has an uneven split and exercises all eight warp slots.
    ids = "79 110 99 101" if preset == "debug" else "79 110 99"
    for mode in ATTENTION_MODES:
        d = root / mode
        d.mkdir()
        (d/"weights.f32").symlink_to(SIM.parent/"tinygpt"/preset/"weights.f32")
        shutil.copyfile(BUILD/"sm.bin", d/"sm.bin")
        (d/"sm-request.txt").write_text(f"{preset} 2 @{mode} {ids}\n")
        print(f"Running {mode}", flush=True)
        with (d/"run.log").open("w") as log:
            subprocess.run([RTL, "--tinygpt-sm", d, "--max-cycles", "100000000",
                            "--perf-log", d/"perf.log"], stdout=log, check=True)
    return root


def compare(root):
    base = root / "serial"
    request = (base/"sm-request.txt").read_text()
    rows = []
    for mode in ATTENTION_MODES:
        d = root / mode
        subprocess.run([SIM, "check", d], check=True)
        expected = request.replace("@serial", "@"+mode)
        if (d/"sm-request.txt").read_text() != expected or (d/"sampling.txt").exists():
            raise ValueError(f"{mode} request differs")
        for name in ("sm.bin", "weights.f32", "device/ids.txt", "device/logits.f32",
                     "device/results.i32", "device/hidden.f32", "device/kv.f32"):
            if (base/name).read_bytes() != (d/name).read_bytes():
                raise ValueError(f"{mode} mismatch: {name}")
        p = profile(d)
        prefill, decode = p["attention_by_step"]
        rows.append(dict(mode=mode, prefill=prefill, decode=decode,
                         append_kv=p["operator_cycles"]["append_kv"],
                         attention=p["attention_cycles"], total=p["total_cycles"],
                         sm1_active=p["sm_counters"]["SM1"]["active"],
                         fp_issue=sum(sm["fp_issue"] for sm in p["sm_counters"].values())))
    if request.startswith("v1 "):
        # For 32-wide heads the only FP issue delta is fewer vector divides.
        # One instruction uses eight scalar FPU requests, across 4 x 4 heads.
        saved = 8 * 4 * 4 * sum(4*n - (n+7)//8 for n in range(1, p["token_write_cycles"]+1))
        if any(rows[0]["fp_issue"] - row["fp_issue"] != saved for row in rows[1:]):
            raise ValueError("unexpected v1 FPU request count after probability reuse")
    if rows[-1]["attention"] >= rows[0]["attention"] or rows[-1]["total"] >= rows[0]["total"]:
        raise ValueError("dual schedule did not reduce cycles")
    with (root/"summary.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    print((root/"summary.csv").read_text(), end="")
    print("PASS 5 schedules, bitwise identical results. Prefill includes append_kv.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--preset", choices=("debug", "v1"), default="debug")
    source.add_argument("--report", type=Path, help="recheck a previous benchmark directory")
    args = parser.parse_args()
    compare(args.report or run(args.preset))
