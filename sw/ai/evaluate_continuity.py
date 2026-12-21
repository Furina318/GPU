"""Probe character and object recall separately from free-running story quality."""
import argparse
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from statistics import mean
import tempfile

from tokenizers import Tokenizer

from evaluate_stories import STEPS, WORD, continuation_stats, model_info, reference


# Each scene has two interchangeable names and two objects. Keep the intervention
# and the cue at identical token positions for all four variants of a scene.
SCENES = (
    (("Lily", "Lucy"), ("book", "ball"),
     "One day, {name} lost her favorite {item} in the park. She looked under the slide, but it was gone.",
     " At last, she found the"),
    (("Tom", "Ben"), ("boat", "kite"),
     "After school, {name} wanted to make a {item} for his friend. He got some paper and asked his dad for help.",
     " They worked together to make the"),
    (("Anna", "Mia"), ("cat", "dog"),
     "One morning, {name} saw a little {item} outside her house. It was cold and hungry, so she ran inside to get some food.",
     " She gave the food to the"),
    (("Sam", "Max"), ("cake", "pie"),
     "On a rainy day, {name} wanted to bake a {item} for his mom. He put on an apron and went into the kitchen.",
     " He started to make the"),
    (("Jane", "Mary"), ("ring", "shell"),
     "At the beach, {name} found a pretty {item} in the sand. She wanted to show it to her sister.",
     " She showed her sister the"),
    (("Jack", "Tim"), ("car", "truck"),
     "One day, {name} broke his red toy {item}. He was sad, but his dad said they could fix it together.",
     " His dad picked up the"),
    (("Sarah", "Sally"), ("hat", "coat"),
     "Before going outside, {name} needed her warm {item}. She looked in her room and asked her mom where it was.",
     " Her mom helped her find the"),
    (("Billy", "John"), ("tower", "castle"),
     "One day, {name} decided to build a big {item} with his blocks. He sat down on the floor and started to work.",
     " He added one more block to the"),
)
SEEDS = (7, 42, 2026)


def probes(tokenizer):
    def encode(text):
        return tokenizer.encode(text, add_special_tokens=False).ids

    for scene, (names, items, template, cue) in enumerate(SCENES):
        prompts = {(i, j): template.format(name=names[i], item=items[j])
                   for i, j in product(range(2), repeat=2)}
        prefixes = {k: encode(v) for k, v in prompts.items()}
        if len({len(v) for v in prefixes.values()}) != 1:
            raise ValueError(f"scene {scene}: unequal token lengths with this BPE")
        for (i, j), text in prompts.items():
            roles = (("name", names[i], names[1-i], " A little later,", (1-i, j)),
                     ("item", items[j], items[1-j], cue, (i, 1-j)))
            yield dict(scene=scene, prompt=text, prefix=prefixes[i, j], roles={
                key: dict(word=word, alternate=alt, cue=encode(stem), target=encode(" "+word),
                          swapped=prefixes[other])
                for key, word, alt, stem, other in roles})


def evaluate(directory, probe, tokenizer):
    prefix = probe["prefix"]
    scores, outputs = {}, []
    for key, role in probe["roles"].items():
        # Score the very same target after the same cue, changing just the
        # earlier name or object. Sum over the target word's BPE tokens.
        def nll(ids):
            return sum(reference(directory, ids+role["cue"], role["target"]))
        scores[key] = nll(role["swapped"]) - nll(prefix)
    sampling = directory / "sampling.txt"
    for seed in SEEDS:
        sampling.write_text(f"0.55 0.9 {seed} 4\n")
        result = continuation_stats(reference(directory, prefix), tokenizer)
        sampling.unlink()
        words = set(WORD.findall(result["text"].lower()))
        for key, role in probe["roles"].items():
            result[key] = role["word"].lower() in words
            result[key+"_alternate"] = role["alternate"].lower() in words
        outputs.append(dict(seed=seed, **result))
    return dict(gain_nats=scores, outputs=outputs)


def summarize(rows):
    report = {}
    for key in ("name", "item"):
        gains = [r["gain_nats"][key] for r in rows]
        report[key] = dict(matched_wins=sum(g > 0 for g in gains), mean_gain_nats=mean(gains))
    for seed in SEEDS:
        samples = [s for r in rows for s in r["outputs"] if s["seed"] == seed]
        report[str(seed)] = {key: sum(s[key] for s in samples)
                             for key in ("name", "item", "name_alternate", "item_alternate")}
        report[str(seed)]["both"] = sum(s["name"] and s["item"] for s in samples)
    return report


def compare(args):
    bpe = (args.data / "tokenizer.json").read_bytes()
    tokenizer = Tokenizer.from_str(bpe.decode())
    valid_sha = sha256((args.data / "valid.u16").read_bytes()).hexdigest()
    bpe_sha = sha256(bpe).hexdigest()
    cases = list(probes(tokenizer))
    report = dict(prompts=len(cases), seeds=SEEDS, steps=STEPS, tokenizer_sha256=bpe_sha)
    for key, run in (("base", args.base), ("candidate", args.run)):
        info = model_info(run, valid_sha, bpe_sha)
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            (directory / "weights.f32").symlink_to((run / "prompt0/weights.f32").resolve())
            for case in cases:
                case[key] = evaluate(directory, case, tokenizer)
        report[key] = dict(weights_sha256=info["weights_sha256"],
                           **summarize([case[key] for case in cases]))
        print(key, report[key], flush=True)
    output = args.run / "continuity"
    output.mkdir(exist_ok=True)
    (output / "summary.json").write_text(json.dumps(report, indent=2)+"\n")
    with (output / "pairs.jsonl").open("w") as f:
        for case in cases:
            print(json.dumps(case, ensure_ascii=False), file=f)
    print(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "base", "run"):
        parser.add_argument(name, type=Path)
    compare(parser.parse_args())
