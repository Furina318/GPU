"""Independently check the exported FP32 traces with scalar Python arithmetic."""

import json
import math
import operator
from pathlib import Path
import struct
import sys


def dot(x, y):
    return sum(map(operator.mul, x, y))


def normalize(x, params, name):
    mean = sum(x) / len(x)
    sd = math.sqrt(sum((v - mean)**2 for v in x) / len(x) + 1e-5)
    return [(v - mean) / sd * scale + bias for v, scale, bias in
            zip(x, params[name + ".weight"][0], params[name + ".bias"][0], strict=True)]


def project(x, params, name):
    return [dot(x, row) + bias for row, bias in
            zip(params[name + ".weight"], params[name + ".bias"][0], strict=True)]


def attention(prefix, width, heads):
    dim = width // heads
    out = []
    for start in range(0, width, dim):
        q = prefix[-1][start:start+dim]
        scores = [dot(q, row[width+start:width+start+dim]) / math.sqrt(dim) for row in prefix]
        peak = max(scores)
        probs = [math.exp(s - peak) for s in scores]
        for col in range(2*width+start, 2*width+start+dim):
            out.append(dot(probs, (row[col] for row in prefix)) / sum(probs))
    return out


def check(directory):
    meta = json.loads((directory / "manifest.json").read_text())
    raw = (directory / "weights.f32").read_bytes()
    params = {}
    for name, info in meta["tensors"].items():
        start = info["offset"]
        params[name] = list(struct.iter_unpack(f'<{info["shape"][1]}f',
                                               raw[start:start+info["bytes"]]))

    def trace(name, cols):
        return list(struct.iter_unpack(f"<{cols}f", (directory / f"fp32.{name}.f32").read_bytes()))

    def compare(values, expected, where):
        for col, (a, b) in enumerate(zip(values, expected, strict=True)):
            if not (math.isfinite(a) and math.isfinite(b)) or abs(a - b) > 1e-4 + 1e-4 * abs(b):
                raise ValueError(f"{directory.name} {where} column {col}: {a} vs {b}")

    d = meta["width"]
    layers = [trace(f"layer{i}", d) for i in range(meta["layers"])]
    logits = trace("logits", meta["vocab"])
    ids = meta["input_ids"].copy()
    past = [[] for _ in layers]
    positions = len(ids) + meta["steps"] - 1
    for pos in range(positions):
        x = list(map(operator.add, params["embedding"][ids[pos]], params["position"][pos]))
        for i, layer in enumerate(layers):
            p = f"blocks.{i}."
            past[i].append(project(normalize(x, params, p+"ln1"), params, p+"qkv"))
            attn = attention(past[i], d, meta["heads"])
            x = list(map(operator.add, x, project(attn, params, p+"out")))
            ff = project(normalize(x, params, p+"ln2"), params, p+"up")
            gelu = [0.5*v*(1 + math.tanh(math.sqrt(2/math.pi)*(v + 0.044715*v**3))) for v in ff]
            x = list(map(operator.add, x, project(gelu, params, p+"down")))
            compare(x, layer[pos], f"position {pos}, layer {i}")
        step = pos + 1 - len(meta["input_ids"])
        if step >= 0:
            x = normalize(x, params, "final_norm")
            scores = [dot(x, row) for row in params["embedding"]]
            compare(scores, logits[step], f"step {step} logits")
            ids.append(scores.index(max(scores)))
    print(f"PASS {directory.name} Python reference, {positions} positions")


if __name__ == "__main__":
    for model in ("debug", "v1"):
        check(Path(sys.argv[1]) / model)
