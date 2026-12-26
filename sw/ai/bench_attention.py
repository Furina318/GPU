"""Compare attention or operator schedules with identical weights and SM code."""
import argparse
import csv
from pathlib import Path
import shutil
import subprocess
import tempfile

from infer import BUILD, RTL, SIM
from profile_sm import ATTENTION_MODES, OP_MODES, profile


def run(preset, operators, rtl=RTL):
    parent = BUILD / ("operators" if operators else "attention")
    parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix=preset+"-", dir=parent))
    print(root, flush=True)
    # The v1 case has an uneven split and exercises all eight warp slots.
    ids = "79 110 99 101" if preset == "debug" else "79 110 99"
    for mode in (OP_MODES if operators else ATTENTION_MODES):
        d = root / mode
        d.mkdir()
        (d/"weights.f32").symlink_to(SIM.parent/"tinygpt"/preset/"weights.f32")
        shutil.copyfile(BUILD/"sm.bin", d/"sm.bin")
        flags = f"@dual +{mode}" if operators else f"@{mode}"
        (d/"sm-request.txt").write_text(f"{preset} 2 {flags} {ids}\n")
        print(f"Running {mode}", flush=True)
        with (d/"run.log").open("w") as log:
            subprocess.run([rtl, "--tinygpt-sm", d, "--max-cycles", "100000000",
                            "--perf-log", d/"perf.log"], stdout=log, check=True)
    return root


def compare(root, operators):
    modes = OP_MODES if operators else ATTENTION_MODES
    # Older reports predate the fused and history modes.
    if (root / "summary.csv").exists() and not (root / modes[-1]).is_dir():
        with (root / "summary.csv").open() as stream:
            old = tuple(row["mode"] for row in csv.DictReader(stream))
            if old and old == modes[:len(old)]:
                modes = old
    base = root / modes[0]
    request = (base/"sm-request.txt").read_text()
    rows = []
    for mode in modes:
        d = root / mode
        subprocess.run([SIM, "check", d], check=True)
        flag = "@dual +" if operators else "@"
        expected = request.replace(flag+modes[0], flag+mode)
        if (flag+modes[0] not in request or (d/"sm-request.txt").read_text() != expected
                or (d/"sampling.txt").exists()):
            raise ValueError(f"{mode} request differs")
        for name in ("sm.bin", "weights.f32", "device/ids.txt", "device/logits.f32",
                     "device/results.i32", "device/hidden.f32", "device/kv.f32"):
            if (base/name).read_bytes() != (d/name).read_bytes():
                raise ValueError(f"{mode} mismatch: {name}")
        p = profile(d)
        prefill, decode = ((p["prefill_cycles"], p["decode_cycles"][0])
                           if operators else p["attention_by_step"])
        rows.append(dict(mode=mode, prefill=prefill, decode=decode,
                         append_kv=p["operator_cycles"]["append_kv"],
                         attention=p["attention_cycles"], total=p["total_cycles"],
                         sm1_active=p["sm_counters"]["SM1"]["active"],
                         fp_issue=sum(sm["fp_issue"] for sm in p["sm_counters"].values())))
        if operators:
            cycles = p["operator_cycles"]
            rows[-1].update({key: cycles[key] for key in ("norm", "norm_quant", "quant", "post", "gelu")})
            rows[-1]["quant"] += cycles["quant_columns"]
            rows[-1]["gelu"] += cycles["peak_gelu"] + cycles["post_gelu"]
    if operators:
        # Each extra prefill LayerNorm warp converts width to float once
        # (eight lanes). Both norms in each block do this, final norm doesn't.
        layers = 4 if request.startswith("v1 ") else 1
        prefill_rows = p["token_write_cycles"] - 1
        for row in rows:
            slots = {"multi": 4, "dual": 8, "fused": 8, "columns": 8}.get(row["mode"], 1)
            extra = 8 * 2 * layers * (min(prefill_rows, slots)-1)
            if layers == 4 and row["mode"] == "columns":
                # Per decode layer, K128 adds 8 peak comparisons and 3 scale
                # divisions. K512 adds 120 comparisons and 7 scale divisions.
                extra += layers * (8 + 3 + 120 + 7)
            if row["fp_issue"] - rows[0]["fp_issue"] != extra:
                raise ValueError(f"unexpected FPU issue count for {row['mode']}")
    elif request.startswith("v1 "):
        # For 32-wide heads the only FP issue delta is fewer vector divides.
        # Serial computes 32 divides per position. Reuse computes one,
        # including in the last partially occupied group of each head.
        lengths = range(1, p["token_write_cycles"]+1)
        saved = 4 * 4 * sum(31*n for n in lengths)
        if (root/"summary.csv").exists():
            # Legacy attention images also divided all padded lanes.
            old_saved = 8*4*4*sum(4*n - (n+7)//8 for n in lengths)
            if rows[0]["fp_issue"] - rows[1]["fp_issue"] == old_saved:
                saved = old_saved
        if any(rows[0]["fp_issue"] - row["fp_issue"] != saved for row in rows[1:]):
            raise ValueError("unexpected v1 FPU request count after probability reuse")
    if (rows[-1]["total"] >= rows[0]["total"]
            or (not operators and rows[-1]["attention"] >= rows[0]["attention"])):
        raise ValueError("dual schedule did not reduce cycles")
    with (root/"summary.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    print((root/"summary.csv").read_text(), end="")
    scope = "all operators" if operators else "attention including append_kv"
    print(f"PASS {len(modes)} schedules, bitwise identical results. Prefill/decode cover {scope}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rtl", type=Path, default=RTL)
    parser.add_argument("--operators", action="store_true", help="vary operators with attention fixed at dual")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--preset", choices=("debug", "v1"), default="debug")
    source.add_argument("--report", type=Path, help="recheck a previous benchmark directory")
    args = parser.parse_args()
    compare(args.report or run(args.preset, args.operators, args.rtl), args.operators)
