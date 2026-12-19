"""Download bounded prefixes of the two original TinyStories text splits."""
import argparse
import hashlib
import json
from pathlib import Path
from urllib.request import Request, urlopen

REVISION = "f54c09fd23315a6f9c86f9dc80f725de7d8f9c64"
URL = "https://huggingface.co/datasets/roneneldan/TinyStories/resolve/" + REVISION
END = b"<|endoftext|>"


def fetch(directory, split, size):
    url = f"{URL}/TinyStories-{split}.txt"
    request = Request(url, headers={"Range": f"bytes=0-{size-1}"})
    with urlopen(request, timeout=120) as response:
        if response.status == 206 and not response.headers.get("Content-Range", "").startswith("bytes 0-"):
            raise ValueError("unexpected range")
        data = response.read(size)
    if len(data) < size:
        raise ValueError(f"{split} incomplete download: {len(data)} bytes")
    # A range may end halfway through a multibyte character or a story.
    data = data[:data.rindex(END) + len(END)]
    data.decode("utf-8")
    (directory / f"{split}.txt").write_bytes(data)
    info = dict(url=url, requested_bytes=size, bytes=len(data),
                stories=data.count(END), sha256=hashlib.sha256(data).hexdigest())
    print(split, info, flush=True)
    return info


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--train-mib", type=int, default=48)
    parser.add_argument("--valid-mib", type=int, default=1)
    args = parser.parse_args()
    if min(args.train_mib, args.valid_mib) <= 0:
        parser.error("expected positive split sizes in MiB")
    args.directory.mkdir(parents=True, exist_ok=True)
    splits = {split: fetch(args.directory, split, mb * 2**20)
              for split, mb in (("valid", args.valid_mib), ("train", args.train_mib))}
    (args.directory / "source.json").write_text(json.dumps(splits, indent=2) + "\n")
