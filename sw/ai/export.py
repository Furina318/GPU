"""Evaluate the best TinyStories checkpoint and export C++/RTL comparison cases."""
import argparse
import copy
import csv
import hashlib
import json
import math
from pathlib import Path
import shutil
import struct
import subprocess

import numpy as np
from tokenizers import Tokenizer
import torch
from torch import nn
import torch.nn.functional as F

from train import TinyGPT, VOCAB, CONTEXT, load_tokens, windows


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def quantize(x):
    scale = x.abs().amax(dim=-1, keepdim=True) / 127
    scale = torch.where(scale == 0, 1, scale)
    return torch.round(x / scale).clamp(-127, 127), scale


class QuantLinear(nn.Module):
    def __init__(self, layer):
        super().__init__()
        self.weight, self.scale = quantize(layer.weight)
        self.bias = getattr(layer, "bias", None)

    def forward(self, x):
        q, s = quantize(x)
        # K <= 512, so every intermediate integer sum fits the 24-bit FP32
        # significand. CPU FP32 GEMM avoids a slow scalar int32 validation loop.
        y = (F.linear(q, self.weight) * s) * self.scale.T
        return y if self.bias is None else y + self.bias


def quant_model(model):
    blocks = copy.deepcopy(model.blocks)
    for block in blocks:
        for name in ("qkv", "out", "up", "down"):
            setattr(block, name, QuantLinear(getattr(block, name)))
    head = QuantLinear(model.embedding)

    def forward(ids):
        x = head.weight[ids] * head.scale[ids] + model.position.weight[:ids.shape[1]]
        return head(model.final_norm(blocks(x)))
    return forward


def metrics(model, batch):
    quantized = quant_model(model)
    fp_ce = q_ce = matches = 0
    for chunk in batch.split(16):
        inputs, labels = chunk[:, :-1], chunk[:, 1:].reshape(-1)
        f = model(inputs).flatten(0, 1)
        q = quantized(inputs).flatten(0, 1)
        fp_ce += F.cross_entropy(f, labels, reduction="sum").item()
        q_ce += F.cross_entropy(q, labels, reduction="sum").item()
        matches += (f.argmax(-1) == q.argmax(-1)).sum().item()
    n = len(batch)*CONTEXT
    return dict(tokens=n, fp_ce=fp_ce/n, w8a8_ce=q_ce/n, fp_ppl=math.exp(fp_ce/n),
                w8a8_ppl=math.exp(q_ce/n), relative_ppl=math.expm1((q_ce-fp_ce)/n),
                top1_agreement=matches/n)


def write_weights(model, directory):
    tensors = {}
    with (directory / "weights.f32").open("wb") as f:
        for name, tensor in model.state_dict().items():
            if name in ("embedding.weight", "position.weight"):
                name = name.split(".")[0]
            array = np.atleast_2d(tensor.numpy()).astype("<f4", copy=False)
            tensors[name] = dict(shape=array.shape, offset=f.tell(), bytes=array.nbytes)
            f.write(array.tobytes())
    return tensors


def write_qkv_manifest(directory, stage):
    words = struct.unpack("<16I", (directory / f"{stage}.cmd.u32").read_bytes())
    if words[:2] != (0x100018, 0xffffffff):
        raise ValueError("expected a synchronous GEMM with no semaphore")
    a, w, c = words[2:5]
    count = (words[5] & 65535) * (words[5] >> 16)
    body = " ".join(hex(v) for v in words[2:])
    (directory / f"{stage}.kmeta").write_text(
        f"schema 1\nname qkv-{stage}\nmem {a:#x} file={stage}.a.i8\n"
        f"mem {w:#x} file=qkv.w.i8\ncmd gemm {body}\n"
        f"check {c:#x} words={count} file={stage}.c.i32\n")


def export_prompt(args, config, model, tokenizer, prompt, idx, step):
    out = args.run / f"prompt{idx}"
    out.mkdir(exist_ok=True)
    tensors = write_weights(model, out)
    shutil.copyfile(args.data / "tokenizer.json", out / "tokenizer.json")
    cmd = [str(args.executable.resolve()), "v1", str(out.resolve()), *map(str, prompt["ids"])]
    subprocess.run(cmd, check=True)
    with (out / "tokens.tsv").open() as file:
        rows = list(csv.DictReader(file, delimiter="\t"))
    if len(rows) != 16 or any(row["w8a8"] != row["simu"] for row in rows):
        raise ValueError("CP generation diverged from host")
    # Compare checkpoint export on exactly the prefix seen by C++ at each step.
    logits = np.fromfile(out / "fp32.logits.f32", dtype="<f4").reshape(16, VOCAB)
    prefix = prompt["ids"].copy()
    max_error = 0.
    for i, row in enumerate(rows):
        scores = model(torch.tensor([prefix]))[0, -1].numpy()
        np.testing.assert_allclose(logits[i], scores, rtol=1.e-4, atol=1.e-4)
        max_error = max(max_error, float(np.max(np.abs(logits[i] - scores))))
        prefix.append(int(row["fp32"]))
    for stage in ("prefill", "decode"):
        write_qkv_manifest(out, stage)
    generated = {name: [int(r[name]) for r in rows] for name in ("fp32", "w8a8", "simu")}
    meta = {key: config[key] for key in ("layers", "heads", "width", "context", "vocab",
                                        "seed", "parameters", "revision")}
    meta.update(format="fp32-le", trained=True, checkpoint_step=step, input_ids=prompt["ids"],
                steps=16, command=cmd, tensors=tensors, max_logit_error=max_error,
                generated=generated, decoded={k: tokenizer.decode(v, skip_special_tokens=False)
                                              for k, v in generated.items()})
    meta["sha256"] = {p.name: digest(p) for p in sorted(out.iterdir())
                      if p.is_file() and p.name != "manifest.json"}
    (out / "manifest.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(prompt["text"] + meta["decoded"]["simu"], flush=True)


@torch.inference_mode()
def export(args):
    torch.set_num_threads(4)
    config = json.loads((args.run / "config.json").read_text())
    info = config["dataset"]
    ckpt = torch.load(args.run / "best.pt", map_location="cpu", weights_only=True)
    if digest(args.data / "tokenizer.json") != ckpt["tokenizer_sha256"]:
        raise ValueError("wrong tokenizer for checkpoint")
    tokenizer = Tokenizer.from_file(str(args.data / "tokenizer.json"))
    model = TinyGPT()
    model.load_state_dict(ckpt["model"])
    model.eval()
    ids = load_tokens(args.data, info, "valid")
    valid = windows(ids)[:config["valid_tokens"] // CONTEXT]
    stats = metrics(model, valid)
    if not math.isclose(stats["fp_ce"], ckpt["valid_ce"], abs_tol=1.e-5):
        raise ValueError("validation loss changed on reload")
    stats.update(step=ckpt["step"], baseline_ce=config["baseline_ce"],
                 checkpoint_sha256=digest(args.run / "best.pt"))
    # The final selection label is ids[valid_tokens]. Start a separate
    # evaluation at the next story so no story influences both measurements.
    last = config["valid_tokens"]
    ends = (ids[last:] == info["eos"]).nonzero().flatten()
    if len(ends):
        start = last + int(ends[0]) + 1
        if len(ids) - start > CONTEXT:
            stats["held_out"] = metrics(model, windows(ids[start:]))
            stats["held_out"]["start_token"] = start
    print(stats, flush=True)
    for i, prompt in enumerate(info["prompts"]):
        export_prompt(args, config, model, tokenizer, prompt, i, ckpt["step"])
    (args.run / "metrics.json").write_text(json.dumps(stats, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("run", type=Path)
    parser.add_argument("executable", type=Path)
    export(parser.parse_args())
