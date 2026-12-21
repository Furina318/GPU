"""Run the public text entry point against an exported TinyStories model."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile


INFER = Path(__file__).resolve().parents[3] / "sw/ai/infer.py"


def check(model, out):
    def generate(*args, stdin="", error=None):
        cmd = [sys.executable, INFER, "--no-build", "--model", model,
               "--tokens", "1", "--output", out, *args]
        p = subprocess.run(cmd, input=stdin, text=True, capture_output=True)
        if error:
            if p.returncode != 2 or error not in p.stderr:
                raise AssertionError((p.returncode, p.stderr))
            return
        if p.returncode:
            raise AssertionError(p.stderr)
        directory = Path(p.stdout.split("本次目录 ")[1].splitlines()[0])
        return json.loads((directory / "result.json").read_text())

    prompt = "Once\nI can't $(echo test) 💻"
    path = out / "test prompt.txt"
    path.write_text(prompt, encoding="utf-8")
    a = generate("--prompt", prompt, "--verify")
    b = generate("--prompt-file", path)
    if a["prompt"] != prompt or a["input_ids"] != b["input_ids"] or a["text"] != b["text"]:
        raise AssertionError("command line and UTF-8 file differ")
    if not a["verified"] or b["verified"] or not a["text"].startswith(prompt):
        raise AssertionError("prompt round trip or verification failed")
    if generate(stdin="Once\n")["text"] != generate("--prompt", "Once")["text"]:
        raise AssertionError("stdin and command line differ")
    options = ["--prompt", "Once", "--tokens", "3", "--temperature", "0.8",
               "--top-p", "0.9", "--no-repeat-ngram", "4", "--seed", "42"]
    a = generate(*options, "--attention", "serial", "--ops", "single")
    b = generate(*options, "--verify")
    if a["generated_ids"] != b["generated_ids"] or b["attention"] != "dual":
        raise AssertionError("seeded sampling differs across attention modes")
    if (a["ops"], b["ops"]) != ("single", "dual"):
        raise AssertionError("operator mode differs from request")
    generate("--prompt", "Once", "--temperature", "nan", error="temperature")
    generate("--prompt", "Once", "--top-p", "0.9", error="top-p")
    generate("--prompt", "Once", "--attention", "invalid", error="--attention")
    generate("--prompt", "Once", "--ops", "invalid", error="--ops")
    generate("--prompt", "  ", error="提示词不能为空")
    generate("--prompt", " Once" * 129, error="不能超过")
    generate("--prompt", "Once", "--tokens", "0", error="生成数应为正")
    generate("--prompt", "Once", "--fixture", error="--fixture")
    print("PASS text, UTF-8 file, stdin and invalid requests")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(sys.argv[1]).resolve(), Path(tmp))
