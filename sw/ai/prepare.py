"""Train a byte-level BPE on complete training stories, then encode both splits."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import tokenizers
from tokenizers import Tokenizer, decoders, models, pre_tokenizers, trainers

from fetch_stories import END

EOS = END.decode()
VOCAB = 1024


def stories(path, seen):
    # Drop an unterminated tail; never fit merges across a story boundary.
    records = []
    for index, story in enumerate(path.read_text(encoding="utf-8").split(EOS)[:-1]):
        story = story.strip()
        key = sha256(story.encode()).hexdigest()
        if story and key not in seen:
            seen.add(key)
            records.append((index, key, story))
    if not records:
        raise ValueError(f"no distinct complete stories in {path}")
    return records


def prepare(directory, reuse_tokenizer=None):
    source = json.loads((directory / "source.json").read_text())
    seen = set()
    splits = {}
    # When expanding a corpus, hold out all existing validation stories
    # before deduplicating the additional training stories.
    order = ("valid", "train") if reuse_tokenizer else ("train", "valid")
    for split in order:
        path = directory / f"{split}.txt"
        if sha256(path.read_bytes()).hexdigest() != source[split]["sha256"]:
            raise ValueError(f"{split} checksum mismatch")
        splits[split] = stories(path, seen)
    if reuse_tokenizer:
        tokenizer = Tokenizer.from_file(str(reuse_tokenizer))
    else:
        tokenizer = Tokenizer(models.BPE())
        tokenizer.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
        tokenizer.decoder = decoders.ByteLevel()
        trainer = trainers.BpeTrainer(vocab_size=VOCAB, special_tokens=[EOS], show_progress=False,
                                      initial_alphabet=pre_tokenizers.ByteLevel.alphabet())
        tokenizer.train_from_iterator((s for _, _, s in splits["train"]), trainer=trainer)
    eos = tokenizer.token_to_id(EOS)
    if tokenizer.get_vocab_size() != VOCAB or eos != 0:
        raise ValueError("need enough training text for 1024 entries including EOS=0")
    if reuse_tokenizer:
        (directory / "tokenizer.json").write_bytes(reuse_tokenizer.read_bytes())
    else:
        tokenizer.save(str(directory / "tokenizer.json"))
    tokenizer.model.save(str(directory))
    info = dict(source=source, eos=eos, vocab=VOCAB, tokenizers=tokenizers.__version__,
                tokenizer_sha256=sha256((directory / "tokenizer.json").read_bytes()).hexdigest())
    prompts = []
    for split, records in splits.items():
        offset = 0
        binary = directory / f"{split}.u16"
        with binary.open("wb") as data, (directory / f"{split}.tsv").open("w") as listing:
            listing.write("source_index\tsha256\tstart_token\tcount_with_eos\n")
            for i in range(0, len(records), 256):
                chunk = records[i:i+256]
                encoded = tokenizer.encode_batch([x[2] for x in chunk])
                for (idx, key, text), encoding in zip(chunk, encoded, strict=True):
                    ids = encoding.ids
                    if tokenizer.decode(ids) != text or eos in ids:
                        raise ValueError(f"round-trip failure at {split} story {idx}")
                    if split == "valid" and len(prompts) < 3 and len(ids) > 16:
                        prefix = tokenizer.decode(ids[:16])
                        if tokenizer.encode(prefix).ids == ids[:16]:
                            prompts.append(dict(text=prefix, ids=ids[:16], story=idx))
                    data.write(np.asarray(ids + [eos], dtype="<u2").tobytes())
                    listing.write(f"{idx}\t{key}\t{offset}\t{len(ids)+1}\n")
                    offset += len(ids) + 1
        info[split] = dict(stories=len(records), tokens=offset, sha256=sha256(binary.read_bytes()).hexdigest())
        print(split, info[split], flush=True)
    if len(prompts) != 3:
        raise ValueError("insufficient validation prefixes")
    info["prompts"] = prompts
    (directory / "dataset.json").write_text(json.dumps(info, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--reuse-tokenizer", type=Path, help="freeze BPE and prioritize the validation split")
    args = parser.parse_args()
    prepare(args.directory, args.reuse_tokenizer)
