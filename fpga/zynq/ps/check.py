"""Check a bare-metal JTAG dump and/or UART transcript against verified RTL."""
import argparse
import json
from pathlib import Path
import struct

def check(request, dump, uart):
    meta = json.loads((request / "result.json").read_text())
    if not meta["verified"] or meta["backend"] != "tiny":
        raise ValueError("expected a --backend tiny --verify result")
    logits = (request / "device/logits.f32").read_bytes()
    ids = meta["generated_ids"]
    if len(logits) != 4096 * len(ids):
        raise ValueError("invalid RTL logits size")
    records = bytearray()
    lines = []
    for step, token in enumerate(ids):
        checksum = 2166136261
        for bits in struct.unpack_from("<1024I", logits, step * 4096):
            checksum = ((checksum ^ bits) * 16777619) & 0xffffffff
        records.extend(struct.pack("<II", token, checksum))
        lines.append(f"TOKEN {step:08x} {token:08x} {checksum:08x}")
    if dump:
        if Path(dump + ".tokens").read_bytes() != records:
            raise ValueError("ARM token IDs or checksums differ")
        if Path(dump + ".logits").read_bytes() != logits:
            raise ValueError("ARM logits differ")
        print(f"PASS JTAG: {len(ids)} IDs and {len(logits)//4} logits, bit-exact")
    if uart:
        output = uart.read_text().splitlines()
        if output and output[0] == "TINYGPU START":
            output.pop(0)
        if output != lines + ["RESULT 00000000"]:
            raise ValueError(f"unexpected transcript in {uart}")
        print(f"PASS transcript: {len(ids)} IDs and logit checksums")
    if "text" in meta:
        print(meta["text"])

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("--dump", help="prefix for the XSDB .tokens and .logits files")
    parser.add_argument("--uart", type=Path)
    args = parser.parse_args()
    if not (args.dump or args.uart):
        parser.error("supply --dump and/or --uart")
    check(args.request, args.dump, args.uart)
