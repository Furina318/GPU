"""Compare off, serial and overlapped display using the same generated IDs."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
AI = ROOT/"sw/ai"
sys.path.insert(0, str(AI))
from display import raster


def run(backend, model, steps):
    tensors = None
    frames = None
    timing = {}
    for mode in ("off", "serial", "overlap"):
        with tempfile.TemporaryDirectory() as tmp:
            out = subprocess.check_output([
                sys.executable, AI/"infer.py", "--no-build", "--verify", "--fixture",
                "--events", "--display", mode, "--backend", backend, "--model", model,
                "--tokens", str(steps), "--output", tmp], text=True)
            events = [json.loads(line) for line in out.splitlines()]
            assert events[0]["event"] == "start" and events[-1]["event"] == "done"
            assert events[-1]["verified"]
            d, = Path(tmp).iterdir()
            files = [(d/"device"/file).read_bytes() for file in
                     ("ids.txt", "results.i32", "hidden.f32", "kv.f32", "logits.f32")]
            if tensors is None:
                tensors = files
            assert files == tensors, mode
            ids = list(map(int, files[0].split()))
            assert [e["token"] for e in events if e["event"] == "token"] == ids
            rendered = [e for e in events if e["event"] == "frame"]
            if mode == "off":
                assert not rendered
                continue
            if frames is None:
                frames = rendered
            assert frames == rendered and len(frames) == steps
            x = y = 0
            for index, (frame, token) in enumerate(zip(rendered, ids, strict=True)):
                pixels = raster(f"{token} ")
                if x+len(pixels) > 480:
                    x, y = 0, y+8
                assert frame == dict(event="frame", index=index, token=token,
                                     x=x, y=y, bits=pixels.hex())
                x += len(pixels)
            if backend == "rtl":
                stats = events[-1]["rtl"]
                timing[mode] = stats["total_cycles"]
                gfx = stats["display"]
                assert gfx["frames"] == steps and gfx["tail_cycles"] > 0
                assert bool(gfx["overlap_cycles"]) == (mode == "overlap" and steps > 1)
                print(mode, timing[mode], gfx)
    if timing and steps > 1:
        assert timing["overlap"] < timing["serial"]
    print("PASS", backend, steps, "tokens, five outputs and all 2D rectangles")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("sim", "rtl"), default="sim")
    parser.add_argument("--model", type=Path, default=ROOT/"sim/simulator/build/tinygpt/debug")
    args = parser.parse_args()
    run(args.backend, args.model, 2)
    if args.backend == "sim":
        run("sim", args.model, 1)
