"""Time a single v1 attention layer with a populated prefix and a new KV row."""
import argparse
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

from infer import BUILD, RTL

HERE = Path(__file__).resolve().parent


def bits(x):
    return struct.unpack("<I", struct.pack("<f", x))[0]


def images(root):
    shader = (BUILD / "tinygpt.S").read_text()
    for entry in ("attention", "score_half", "gather_scores"):
        source = root / f"{entry}.S"
        source.write_text(shader.replace("j embed", f"j {entry}", 1))
        subprocess.run([sys.executable, HERE.parent / "assembly.py", source, "--format",
                        "image", "-o", root / f"{entry}.bin"], check=True)


def measure(root, n, history, rtl):
    # All scores are zero. Distinct powers of two mark each head and the
    # two ends of its prefix, including the V appended by the upper worker.
    stem = f"{'history' if history else 'dual'}{n}"
    q, key, value, y, scores = 0x80320000, 0x80200000, 0x80210000, 0x80310000, 0x80363000
    args = [q, key, value, y, n-1, 1, 512, 128, bits(1/32**.5), 16384, 2, 2, 0, 1, 4, scores]
    constants = [1, .5, 12582912, 1e-5, 127, .044715, .79788456, 1.4426950408889634,
                 .693145751953125, 1.428606765330187e-6, -80, 1/5040, 1/720, 1/120, 1/24, 1/6]
    initial, appended, expected = bytearray(), bytearray(), bytearray()
    for h in range(4):
        x = float(2**h)
        initial += struct.pack("<32f", *([x, 0]*16)) + bytes(16384-128)
        appended += struct.pack("<32f", *([0, -x]*16))
        expected += struct.pack("<32f", *([x/n, -x/n]*16))
    lines = ["schema 2", f"name {stem}"]
    for addr, data in ((q, bytes(1024)+appended), (key, bytes(65536)), (value, initial)):
        (root / f"{addr}.dat").write_bytes(data)
        lines.append(f"mem {hex(addr)} file={addr}.dat")
    phases = [("score_half", 8), ("gather_scores", 6)] if history else [("attention", 6)]
    for entry, warps in phases:
        params = args.copy()
        if entry == "score_half":
            params[11] = (n+8)//16*8
        lines.append(f"image {entry}.bin")
        lines.extend(f"param {4*i} {hex(v)}" for i, v in enumerate(params + list(map(bits, constants))))
        lines.append(f"launch warps={warps}")
    (root / f"{n}.golden").write_bytes(expected)
    lines.append(f"check {hex(y)} words=128 file={n}.golden")
    manifest = root / f"{stem}.kmeta"
    manifest.write_text("\n".join(lines)+"\n")
    perf = root / f"{stem}.perf"
    with (root / f"{stem}.log").open("w") as log:
        subprocess.run([rtl, "--manifest", manifest, "--check", "--perf-log", perf,
                        "--max-cycles", "2000000"], stdout=log, check=True)
    log = perf.read_text()
    if "AXI vs RTL: OK" not in log:
        raise RuntimeError("AXI accounting failed")
    return tuple(int(re.search(key + r"=(\d+)", log)[1]) for key in ("work", "sm_any"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rtl", type=Path, default=RTL)
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="history-", dir=BUILD))
    print(root, flush=True)
    images(root)
    print("length dual_work history_work dual_sm history_sm saved_work")
    for n in (17, 32, 64, 128):
        base, a = measure(root, n, False, args.rtl)
        split, b = measure(root, n, True, args.rtl)
        # Manifest work includes identical input uploads plus a second image
        # load for history. Resident-image inference avoids that extra load.
        print(n, base, split, a, b, f"{1 - split/base:.2%}", flush=True)


if __name__ == "__main__":
    main()
