"""Generate deterministic, untrained FP32 fixtures using only the standard library."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import random
import struct
import subprocess


def write_weights(directory, layers, width, heads, context, seed):
    rng = random.Random(seed)
    tensors = {}
    path = directory / "weights.f32"
    with path.open("wb") as file:
        def tensor(name, rows, cols, center=0.0, radius=0.04):
            size = rows * cols
            tensors[name] = dict(offset=file.tell(), shape=[rows, cols], bytes=size * 4)
            for _ in range(rows):
                row = (rng.uniform(center - radius, center + radius) for _ in range(cols))
                file.write(struct.pack(f"<{cols}f", *row))

        def norm(name):
            tensor(name + ".weight", 1, width, center=1.0)
            tensor(name + ".bias", 1, width, radius=0.01)

        tensor("embedding", 1024, width)
        tensor("position", context, width)
        for layer in range(layers):
            prefix = f"blocks.{layer}."
            norm(prefix + "ln1")
            norm(prefix + "ln2")
            for name, n, k in (("qkv", 3 * width, width), ("out", width, width),
                               ("up", 4 * width, width), ("down", width, 4 * width)):
                tensor(prefix + name + ".weight", n, k)
                tensor(prefix + name + ".bias", 1, n, radius=0.01)
        norm("final_norm")

    count = path.stat().st_size // 4
    if (layers, width, heads, context) == (4, 128, 4, 128) and count != 940_800:
        raise ValueError(f"unexpected v1 parameter count {count}")
    return dict(format="fp32-le", trained=False, seed=seed, tensors=tensors, parameters=count,
                layers=layers, width=width, heads=heads, context=context, vocab=1024)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    revision = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=False).stdout.strip()
    for name, shape, prompt, steps in [
        ("debug", (1, 32, 2, 16), b"Once", 2),
        ("v1", (4, 128, 4, 128), b"Once upon a time", 16),
    ]:
        directory = args.output / name
        directory.mkdir(parents=True, exist_ok=True)
        metadata = write_weights(directory, *shape, seed=42)
        command = [str(args.executable.resolve()), name, str(directory), *map(str, prompt)]
        subprocess.run(command, check=True)
        metadata.update(revision=revision, python=platform.python_version(), command=command,
                        input_ids=list(prompt), steps=steps, backends=["fp32", "w8a8", "simu"])
        metadata["sha256"] = {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(directory.iterdir()) if p.is_file() and p.name != "manifest.json"
        }
        (directory / "manifest.json").write_text(json.dumps(metadata, indent=2) + "\n")


if __name__ == "__main__":
    main()
