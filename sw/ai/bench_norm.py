"""Check and time fused single-row LayerNorm + INT8 packing on the RTL."""
import argparse
import csv
import math
from pathlib import Path
import random
import re
import struct
import subprocess
import sys
import tempfile

from infer import BUILD, RTL
from profile_sm import NORM_MODES, sm_counters

HERE = Path(__file__).resolve().parent


def f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def row_sum(row, tree):
    if not tree:
        acc = 0.
        for x in row:
            acc = f32(acc+x)
        return acc
    # Reduce four groups independently before summing adjacent group pairs.
    groups = []
    for start in range(0, 128, 32):
        v = row[start:start+32]
        pairs = [f32(v[j]+v[j+8]) for base in (0, 16) for j in range(base, base+8)]
        while len(pairs) > 1:
            h = len(pairs)//2
            pairs = [f32(pairs[j]+pairs[j+h]) for j in range(h)]
        groups.append(pairs[0])
    return f32(f32(groups[0]+groups[1])+f32(groups[2]+groups[3]))


def reference(x, gamma, beta, tree):
    mean = f32(row_sum(x, tree)/128)
    centered = [f32(v-mean) for v in x]
    var = f32(row_sum([f32(v*v) for v in centered], tree)/128)
    inv = f32(1/f32(math.sqrt(f32(var+f32(1.e-5)))))
    y = [f32(f32(f32(v*inv)*g)+b) for v, g, b in zip(centered, gamma, beta)]
    scale = f32(max(map(abs, y))/127) or 1.
    return bytes(round(f32(v/scale)) & 255 for v in y), struct.pack("<f", scale)


def cases():
    rng = random.Random(51)
    def values():
        return [f32(rng.uniform(-2, 2)) for _ in range(128)]
    yield "random", values(), values(), values()
    ones = [1.]*128
    zero = [0.]*128
    yield "constant", ones, ones, zero
    yield "nearby", [f32(8+(i%7)*2**-20) for i in range(128)], ones, zero
    yield "cancel", [float(2**25), 1., -float(2**25), 1.]*32, ones, zero
    for tile in range(4):
        bias = [.5, 1.5, -2.5, 3.5]*32
        bias[32*tile+31] = -127.
        yield f"peak{tile}", zero, ones, bias


def assemble(source, output):
    subprocess.run([sys.executable, HERE.parent / "assembly.py", source, "--format", "image",
                    "-o", output], check=True)


def image(root, entry):
    src = root / f"{entry}.S"
    src.write_text((BUILD / "tinygpt.S").read_text().replace("j embed", f"j {entry}", 1))
    assemble(src, root / f"{entry}.bin")


def run(root, rtl, mode, name, x, gamma, beta):
    decode = mode == "residual_norm"
    entry = mode if decode else ("norm_quant" if mode == "strict" else "norm_tree")
    warps = 4 if decode or mode == "fast" else 1
    stem = f"{name}_{mode}"
    src, packed, g, b, scale = 0x80300000, 0x80280000, 0x80100000, 0x80101000, 0x80360000
    args = [src, packed, g, b, 1, 128, warps, scale]
    inputs = {src: x, g: gamma, b: beta}
    checks = dict(zip((packed, scale), reference(x, gamma, beta, mode in ("tree", "fast"))))
    if decode:
        # C = 0 and unit scales preserve X exactly. Check the residual store
        # as well as the four cooperating warps' packed row and shared scale.
        c, weights, bias = 0x802c0000, 0x80102000, 0x80103000
        args = [c, weights, bias, scale, src, packed, g, b, scale]
        inputs.update({c: [0.]*128, weights: [1.]*128, bias: [0.]*128, scale: [1.]})
        checks[src] = struct.pack("<128f", *x)
    lines = ["schema 2", "name "+stem]
    for addr, row in inputs.items():
        path = root / f"{name}-{addr}.dat"
        path.write_bytes(struct.pack(f"<{len(row)}f", *row))
        lines.append(f"mem {addr:#x} file={path.name}")
    lines.append(f"image {entry}.bin")
    args.extend([0]*(16-len(args)))
    args.extend(struct.unpack("<5I", struct.pack("<5f", 1., .5, 12582912., 1e-5, 127.)))
    lines.extend(f"param {4*i} {word:#x}" for i, word in enumerate(args))
    lines.append(f"launch warps={warps}")
    for addr, data in checks.items():
        path = root / f"{stem}-{addr}.golden"
        path.write_bytes(data)
        lines.append(f"check {addr:#x} words={len(data)//4} file={path.name}")
    manifest = root / f"{stem}.kmeta"
    manifest.write_text("\n".join(lines)+"\n")
    return measure(root, rtl, stem, name, mode, warps)


def run_manifest(root, rtl, stem):
    manifest = root / f"{stem}.kmeta"
    perf = root / f"{stem}.perf"
    with (root / f"{stem}.log").open("w") as out:
        subprocess.run([rtl, "--manifest", manifest, "--check", "--max-cycles", "1000000",
                        "--perf-log", perf], stdout=out, stderr=subprocess.STDOUT, check=True)
    log = perf.read_text()
    if "AXI vs RTL: OK" not in log:
        raise RuntimeError("AXI counters do not match")
    return log


def measure(root, rtl, stem, name, mode, warps):
    log = run_manifest(root, rtl, stem)
    counters = sm_counters(log)
    if counters["SM1"]["active"]:
        raise RuntimeError(f"{stem} used more than one SM")
    stats = {k: counters["SM0"][k] for k in ("active", "barrier", "lsu", "fp_issue", "fp_wait")}
    return dict(case=name, mode=mode, warps=warps, **stats, work=int(re.search(r"work=(\d+)", log)[1]))


def check_sm_scope(root, rtl):
    # Same instructions and addresses as the ISA simulator regression. The
    # second SM launches a partial group and skips one barrier generation.
    source = HERE.parents[1] / "sim/simulator/tests/bar_sm.S"
    assemble(source, root / "bar_sm.bin")
    (root / "bar_sm.golden").write_bytes(struct.pack("<48I", *(i ^ 8 for i in range(48))))
    manifest = root / "bar_sm.kmeta"
    manifest.write_text("schema 2\nname bar_sm\nimage bar_sm.bin\nlaunch warps=6\n"
                        "check 0x80001000 words=48 file=bar_sm.golden\n")
    run_manifest(root, rtl, "bar_sm")


def check_fp_issue(root, rtl):
    # Separate port throughput from shuffle, memory and division latency.
    source = root / "add_sub.S"
    source.write_text("lui r1, 0x40000\nlui r2, 0x3f800\nmov r3, r0\n" +
                      "fadd r3, r3, r1\nfsub r3, r3, r2\n"*32 + """
        wmov r4, wid
        tmov r5, tid
        slli r4, r4, 3
        add r4, r4, r5
        slli r4, r4, 2
        lui r5, -524287
        add r5, r5, r4
        st.g 0(r5), r3
        exit
    """)
    assemble(source, root / "add_sub.bin")
    (root / "add_sub.golden").write_bytes(struct.pack("<f", 32.)*32)
    (root / "add_sub.kmeta").write_text(
        "schema 2\nname add_sub\nimage add_sub.bin\nlaunch warps=4\n"
        "check 0x80001000 words=32 file=add_sub.golden\n")
    stats = measure(root, rtl, "add_sub", "add_sub", "ports", 4)
    if stats["fp_issue"] != 4*8*64:
        raise RuntimeError("unexpected scalar issue count")
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rtl", type=Path, default=RTL)
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="norm-", dir=BUILD))
    print(root, flush=True)
    check_sm_scope(root, args.rtl)
    ports = check_fp_issue(root, args.rtl)
    for entry in ("norm_quant", "norm_tree", "residual_norm"):
        image(root, entry)
    rows = []
    for case in cases():
        runs = [run(root, args.rtl, mode, *case) for mode in NORM_MODES]
        if runs[2]["active"] >= min(row["active"] for row in runs[:2]):
            raise RuntimeError(f"four warps did not reduce latency for {case[0]}")
        rows.extend(runs)
        rows.append(run(root, args.rtl, "residual_norm", *case))
    with (root / "summary.csv").open("w") as out:
        writer = csv.DictWriter(out, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    print((root / "summary.csv").read_text(), end="")
    print(f"FADD/FSUB {ports['fp_issue']} requests in {ports['active']} SM cycles, "
          f"{ports['fp_wait']} warp cycles waiting")


if __name__ == "__main__":
    main()
