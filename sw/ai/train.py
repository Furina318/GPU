"""Train TinyGPT v1 on the prepared TinyStories subset, entirely on CPU."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import platform
import subprocess
import sys
import time

import numpy as np
import torch
from torch import nn
import torch.nn.functional as F

LAYERS, HEADS, WIDTH, CONTEXT, VOCAB = 4, 4, 128, 128, 1024


class Block(nn.Module):
    def __init__(self):
        super().__init__()
        self.ln1 = nn.LayerNorm(WIDTH)
        self.ln2 = nn.LayerNorm(WIDTH)
        self.qkv = nn.Linear(WIDTH, 3*WIDTH)
        self.out = nn.Linear(WIDTH, WIDTH)
        self.up = nn.Linear(WIDTH, 4*WIDTH)
        self.down = nn.Linear(4*WIDTH, WIDTH)

    def forward(self, x):
        b, t, d = x.shape
        q, k, v = (z.view(b, t, HEADS, d//HEADS).transpose(1, 2)
                   for z in self.qkv(self.ln1(x)).chunk(3, dim=-1))
        attn = F.scaled_dot_product_attention(q, k, v, is_causal=True)
        x = x + self.out(attn.transpose(1, 2).reshape(b, t, d))
        return x + self.down(F.gelu(self.up(self.ln2(x)), approximate="tanh"))


class TinyGPT(nn.Module):
    def __init__(self):
        super().__init__()
        self.embedding = nn.Embedding(VOCAB, WIDTH)
        self.position = nn.Embedding(CONTEXT, WIDTH)
        self.blocks = nn.Sequential(*(Block() for _ in range(LAYERS)))
        self.final_norm = nn.LayerNorm(WIDTH)
        for layer in self.modules():
            if isinstance(layer, (nn.Embedding, nn.Linear)):
                nn.init.normal_(layer.weight, std=0.02)
            if isinstance(layer, nn.Linear):
                nn.init.zeros_(layer.bias)

    def forward(self, ids):
        x = self.embedding(ids) + self.position.weight[:ids.shape[1]]
        return F.linear(self.final_norm(self.blocks(x)), self.embedding.weight)


def load_tokens(directory, info, split):
    raw = (directory / f"{split}.u16").read_bytes()
    if hashlib.sha256(raw).hexdigest() != info[split]["sha256"]:
        raise ValueError(f"invalid {split} token checksum")
    return torch.from_numpy(np.frombuffer(raw, dtype="<u2").astype(np.int64))


def windows(tokens):
    return tokens.unfold(0, CONTEXT + 1, CONTEXT)


def loss(model, batch):
    logits = model(batch[:, :-1])
    return F.cross_entropy(logits.flatten(0, 1), batch[:, 1:].reshape(-1))


def smoke_check(batch):
    # This model is discarded. Reset the training seed afterwards.
    model = TinyGPT()
    opt = torch.optim.AdamW(model.parameters(), lr=0.003)
    with torch.no_grad():
        x = batch[:, :-1].clone()
        early = model(x)[:, :64]
        x[:, 64:] = (x[:, 64:] + 1) % VOCAB
        torch.testing.assert_close(model(x)[:, :64], early)
        before = loss(model, batch).item()
    for _ in range(30):
        opt.zero_grad(set_to_none=True)
        loss(model, batch).backward()
        opt.step()
    after = loss(model, batch).item()
    if not after < before / 2:
        raise RuntimeError("small-batch overfit failed")
    return dict(before=before, after=after, steps=30)


@torch.no_grad()
def evaluate(model, batch):
    model.eval()
    value = sum(loss(model, x).item()*len(x) for x in batch.split(16)) / len(batch)
    model.train()
    return value


def train(args):
    torch.set_num_threads(args.threads)
    torch.manual_seed(args.seed)
    info = json.loads((args.data / "dataset.json").read_text())
    tokens = load_tokens(args.data, info, "train")
    train_set = windows(tokens)
    valid = windows(load_tokens(args.data, info, "valid"))[:128]
    if len(train_set) < args.batch or not len(valid):
        raise ValueError("too few tokens")
    freq = torch.bincount(tokens, minlength=VOCAB).double() + 1
    baseline = -torch.log(freq / freq.sum())[valid[:, 1:]].mean().item()
    check = smoke_check(train_set[:2])
    torch.manual_seed(args.seed)
    model = TinyGPT()
    parent = None
    if args.init_from:
        if args.init_from.resolve() == (args.output / "best.pt").resolve():
            raise ValueError("use a separate output directory for continued training")
        ckpt = torch.load(args.init_from, map_location="cpu", weights_only=True)
        if ckpt["tokenizer_sha256"] != info["tokenizer_sha256"]:
            raise ValueError("initial checkpoint requires its original tokenizer")
        model.load_state_dict(ckpt["model"])
        parent = dict(path=str(args.init_from), step=ckpt["step"],
                      sha256=hashlib.sha256(args.init_from.read_bytes()).hexdigest(),
                      valid_ce=evaluate(model, valid))
    params = sum(p.numel() for p in model.parameters())
    if params != 940800:
        raise RuntimeError(f"wrong model size: {params}")
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, betas=(0.9, 0.95), weight_decay=0.1)
    args.output.mkdir(parents=True, exist_ok=True)
    config = dict(seed=args.seed, threads=args.threads, batch=args.batch, steps=args.steps,
                  lr=args.lr, layers=LAYERS, heads=HEADS, width=WIDTH, context=CONTEXT, vocab=VOCAB,
                  parameters=params, torch=str(torch.__version__), python=platform.python_version(),
                  command=sys.argv, source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  revision=subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True,
                                          text=True).stdout.strip(),
                  dataset=info, valid_tokens=len(valid)*CONTEXT, baseline_ce=baseline, overfit=check,
                  initialized_from=parent)
    (args.output / "config.json").write_text(json.dumps(config, indent=2) + "\n")
    print(f"params={params} unigram_ce={baseline:.5f} overfit={check}", flush=True)
    def save_best(step, value):
        torch.save(dict(model=model.state_dict(), step=step, valid_ce=value,
                        tokenizer_sha256=info["tokenizer_sha256"]), args.output / "best.tmp")
        (args.output / "best.tmp").replace(args.output / "best.pt")

    best = float("inf")
    if parent:
        # Reset AdamW and its schedule. Keep the starting weights if validation
        # never improves during this new training run.
        best = parent["valid_ce"]
        save_best(0, best)
        print(f"warm start valid_ce={best:.6f}", flush=True)
    start = time.perf_counter()
    warmup = min(60, max(1, args.steps // 10))
    offset = len(train_set)
    with (args.output / "loss.jsonl").open("w") as log:
        for step in range(1, args.steps+1):
            if offset + args.batch > len(train_set):
                order = torch.randperm(len(train_set))
                offset = 0
            batch = train_set[order[offset:offset+args.batch]]
            offset += args.batch
            phase = max(0, step - warmup) / max(1, args.steps - warmup)
            lr = args.lr * min(step/warmup, 1) * (0.55 + 0.45*math.cos(math.pi*phase))
            opt.param_groups[0]["lr"] = lr
            opt.zero_grad(set_to_none=True)
            ce = loss(model, batch)
            ce.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
            opt.step()
            record = dict(step=step, tokens=step*args.batch*CONTEXT, lr=lr, train_ce=ce.item())
            if step == 1 or step % 100 == 0 or step == args.steps:
                value = evaluate(model, valid)
                record.update(valid_ce=value, valid_ppl=math.exp(value))
                if value < best:
                    best = value
                    save_best(step, best)
            record["seconds"] = round(time.perf_counter()-start, 3)
            print(json.dumps(record), file=log, flush=True)
            if "valid_ce" in record or step % 20 == 0:
                print(record, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--batch", type=int, default=64)
    parser.add_argument("--steps", type=int, default=1221)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--lr", type=float, default=0.0015)
    parser.add_argument("--init-from", type=Path, help="load compatible weights with a fresh optimizer")
    args = parser.parse_args()
    if min(args.threads, args.batch, args.steps, args.lr) <= 0:
        parser.error("expected positive thread count, batch size, steps and learning rate")
    train(args)
