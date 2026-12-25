"""RTL checks for single-row activation scales, packing and divide throughput."""
import argparse
import csv
from pathlib import Path
import random
import re
import struct
import tempfile

from bench_norm import f32, image, run_manifest
from infer import BUILD, RTL
from profile_sm import sm_counters


def fixtures(width):
    rng = random.Random(51)
    yield "random", [f32(rng.uniform(-3, 3)) for _ in range(width)]
    yield "zero", [0.] * width
    for warp in range(4 if width == 128 else 8):
        # The 512-wide producer walks 8 contiguous lanes at stride 64.
        x = [.5, -1.5, 2.5, -3.5] * (width//4)
        x[32*warp+31 if width == 128 else 448+8*warp+7] = -127.
        yield f"peak{warp}", x


def measure(root, rtl, case, x, columns):
    width = len(x)
    entry = "quant_columns" if columns else "quant"
    stem = f"{entry}_{width}_{case}"
    warps = (4 if width == 128 else 8) if columns else 1
    source, dest, scale, peaks = 0x80320000, 0x80280000, 0x80360000, 0x80360800
    args = [source, dest, scale] + ([width, peaks] if columns else [1, width, 1])
    lines = ["schema 2", f"name {stem}"]
    data = root / f"{stem}.dat"
    data.write_bytes(struct.pack(f"<{width}f", *x))
    lines.append(f"mem {source:#x} file={data.name}")
    if columns and width == 512:
        maxima = [max(abs(v) for i, v in enumerate(x) if i//8 % 8 == w) for w in range(8)]
        local = root / f"{stem}.peaks"
        local.write_bytes(struct.pack("<8f", *maxima))
        lines.append(f"mem {peaks:#x} file={local.name}")
    lines.append(f"image {entry}.bin")
    args += [0]*(16-len(args))
    args.extend(struct.unpack("<5I", struct.pack("<5f", 1., .5, 12582912., 1e-5, 127.)))
    lines.extend(f"param {4*i} {v:#x}" for i, v in enumerate(args))
    lines.append(f"launch warps={warps}")
    s = f32(max(map(abs, x))/127) or 1.
    packed = bytes(round(f32(v/s)) & 255 for v in x)
    for addr, ref in ((dest, packed), (scale, struct.pack("<f", s))):
        golden = root / f"{stem}-{addr}.golden"
        golden.write_bytes(ref)
        lines.append(f"check {addr:#x} words={len(ref)//4} file={golden.name}")
    (root / f"{stem}.kmeta").write_text("\n".join(lines)+"\n")
    log = run_manifest(root, rtl, stem)
    sm = sm_counters(log)
    if bool(sm["SM1"]["active"]) != (warps == 8):
        raise ValueError("wrong SM placement")
    return dict(case=case, width=width, warps=warps,
                cycles=int(re.search(r"sm_any=(\d+)", log)[1]),
                fp_issue=sum(v["fp_issue"] for v in sm.values()),
                fp_wait=sum(v["fp_wait"] for v in sm.values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rtl", type=Path, default=RTL)
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="quant-", dir=BUILD))
    print(root, flush=True)
    for entry in ("quant", "quant_columns"):
        image(root, entry)
    rows = []
    for width in (128, 512):
        for name, data in fixtures(width):
            if name == "random":
                base = measure(root, args.rtl, name, data, False)
                rows.append(base)
            after = measure(root, args.rtl, name, data, True)
            if name == "random" and after["cycles"] >= base["cycles"]:
                raise ValueError(f"column quantization regression for K={width}")
            rows.append(after)
    with (root/"summary.csv").open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    print((root/"summary.csv").read_text(), end="")


if __name__ == "__main__":
    main()
