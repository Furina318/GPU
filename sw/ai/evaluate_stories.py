"""Compare exported v1 weights on identical held-out TinyStories prefixes.

Use the offline W8A8 shader reference for throughput. A matched-prefix win
measures sensitivity to context, not the logical correctness of a story.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
from statistics import mean
import struct
import subprocess
import tempfile

from tokenizers import Tokenizer

from infer import SIM

PREFIX, STEPS, SKIP = 32, 48, 8
SAMPLING = "0.55 0.9 42 4"
WORD = re.compile(r"[a-z]+(?:'[a-z]+)?")
SENTENCE_END = re.compile(r"[.!?](?=[\"'\s]|$)")


def model_info(run, valid_sha, bpe_sha):
    config = json.loads((run / "config.json").read_text())
    metrics = json.loads((run / "metrics.json").read_text())
    model = run / "prompt0"
    manifest = json.loads((model / "manifest.json").read_text())
    weights_sha = sha256((model / "weights.f32").read_bytes()).hexdigest()
    if (config["dataset"]["valid"]["sha256"] != valid_sha or
            config["dataset"]["tokenizer_sha256"] != bpe_sha or
            manifest["sha256"]["tokenizer.json"] != bpe_sha or
            manifest["sha256"]["weights.f32"] != weights_sha or
            manifest["checkpoint_step"] != metrics["step"]):
        raise ValueError(f"{run}: mismatched validation data, tokenizer or exported weights")
    held = metrics["held_out"]
    return dict(weights_sha256=weights_sha, step=metrics["step"], start=held["start_token"],
                fp_ppl=held["fp_ppl"], w8a8_ppl=held["w8a8_ppl"])


def select(raw, start, tokenizer, count):
    ids = [x for x, in struct.iter_unpack("<H", raw)]
    if not 0 < start < len(ids) or ids[start-1] != 0:
        raise ValueError("held-out split must start on a story boundary")
    cases = {}
    for end in range(start, len(ids)):
        if ids[end] != 0:
            continue
        story = ids[start:end]
        start = end + 1
        prefix, suffix = story[:PREFIX], story[PREFIX:PREFIX+STEPS]
        # Equal-length prompts, no mid-word cut, no duplicated prefix.
        if len(suffix) != STEPS or not tokenizer.decode(suffix).startswith(" "):
            continue
        if tokenizer.encode(tokenizer.decode(prefix)).ids != prefix:
            continue
        key = sha256(struct.pack(f"<{PREFIX}H", *prefix)).hexdigest()
        cases.setdefault(key, (prefix, suffix))
    if not 2 <= count <= len(cases):
        raise ValueError(f"need 2 to {len(cases)} distinct held-out prefixes")
    return [cases[k] for k in sorted(cases)[:count]]


def reference(directory, prefix, target=None):
    steps = STEPS if target is None else len(target)
    request = f"v1 {steps} @dual +dual " + " ".join(map(str, prefix))
    (directory / "sm-request.txt").write_text(request + "\n")
    mode = "score" if target else "reference"
    result = subprocess.run([SIM, mode, directory], input=" ".join(map(str, target or [])),
                            text=True, stdout=subprocess.PIPE, check=True)
    values = list(map(float if target else int, result.stdout.split()))
    if len(values) != steps:
        raise ValueError("incomplete continuation")
    return values


def continuation_stats(ids, tokenizer):
    # Fixed inference budget, but a new story after EOS doesn't count.
    continuation = ids[:ids.index(0)] if 0 in ids else ids
    text = tokenizer.decode(continuation)
    words = WORD.findall(text.lower())
    grams = list(zip(words, words[1:], words[2:], words[3:]))
    return dict(ids=ids, text=text, length=len(continuation), sentence_end=bool(SENTENCE_END.search(text)),
                fourgrams=len(grams), repeated=len(grams)-len(set(grams)))


def evaluate(run, cases, tokenizer):
    rows = []
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        (directory / "weights.f32").symlink_to((run / "prompt0/weights.f32").resolve())
        sampling = directory / "sampling.txt"
        for i, (prefix, suffix) in enumerate(cases):
            # Condition on the same first 8 suffix tokens before scoring.
            # Rotate prefixes to preserve their length and distribution.
            matched = reference(directory, prefix, suffix)
            other = reference(directory, cases[i-1][0], suffix)
            greedy = continuation_stats(reference(directory, prefix), tokenizer)
            sampling.write_text(SAMPLING + "\n")
            story = continuation_stats(reference(directory, prefix), tokenizer)
            sampling.unlink()
            rows.append(dict(greedy=greedy, story=story, nll=mean(matched[SKIP:]),
                             shuffled_nll=mean(other[SKIP:])))
            if (i+1) % 32 == 0:
                print(run, i+1, "stories", flush=True)
    return rows


def summarize(rows):
    gaps = [r["shuffled_nll"]-r["nll"] for r in rows]
    result = dict(matched_wins=sum(g > 0 for g in gaps), mean_gain_nats=mean(gaps))
    for mode in ("greedy", "story"):
        outputs = [r[mode] for r in rows]
        total = sum(o["fourgrams"] for o in outputs)
        result[mode] = dict(with_repeat=sum(o["repeated"] > 0 for o in outputs),
                            with_sentence_end=sum(o["sentence_end"] for o in outputs),
                            repeat_fraction=sum(o["repeated"] for o in outputs)/total if total else None,
                            mean_length=mean(o["length"] for o in outputs))
    return result


def compare(args):
    raw = (args.data / "valid.u16").read_bytes()
    bpe = (args.data / "tokenizer.json").read_bytes()
    valid_sha, bpe_sha = sha256(raw).hexdigest(), sha256(bpe).hexdigest()
    tokenizer = Tokenizer.from_str(bpe.decode())
    runs = {"base": args.base, "candidate": args.run}
    models = {name: model_info(run, valid_sha, bpe_sha) for name, run in runs.items()}
    if models["base"]["start"] != models["candidate"]["start"]:
        raise ValueError("held-out boundaries differ")
    if models["base"]["weights_sha256"] == models["candidate"]["weights_sha256"]:
        raise ValueError("select two different exports using BASE_RUN and RUN")
    cases = select(raw, models["base"]["start"], tokenizer, args.count)
    results = {}
    for name, run in runs.items():
        results[name] = evaluate(run, cases, tokenizer)
        models[name].update(summarize(results[name]))
    summary = dict(count=len(cases), prefix=PREFIX, steps=STEPS, skip=SKIP, sampling=SAMPLING,
                   valid_sha256=valid_sha, tokenizer_sha256=bpe_sha, models=models)
    out = args.run / "stories"
    out.mkdir(exist_ok=True)
    with (out / "pairs.jsonl").open("w") as f:
        for i, (prefix, suffix) in enumerate(cases):
            pair = dict(prefix=prefix, prompt=tokenizer.decode(prefix), target=suffix,
                        base=results["base"][i], candidate=results["candidate"][i])
            print(json.dumps(pair, ensure_ascii=False), file=f)
    report = json.dumps(summary, indent=2)
    (out / "summary.json").write_text(report + "\n")
    print(report, out, sep="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("base", type=Path)
    parser.add_argument("run", type=Path)
    parser.add_argument("--count", type=int, default=128)
    compare(parser.parse_args())
