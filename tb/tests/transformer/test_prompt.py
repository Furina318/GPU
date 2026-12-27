"""Run the public text entry point against an exported TinyStories model."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile


INFER = Path(__file__).resolve().parents[3] / "sw/ai/infer.py"


def check_incremental_decode():
    sys.path.insert(0, str(INFER.parent))
    from infer import stream_tokens

    class Bytes:
        def decode(self, ids, skip_special_tokens):
            return bytes(ids).decode("utf-8", errors="replace")

    out, log = io.StringIO(), io.StringIO()
    ids = list("X雪".encode()) + [0xf0]

    def steps():
        yield "Loaded SM image and model, cycles=1\n"
        for i, token in enumerate(ids):
            yield f"Step {i} id={token} GEMM=1 SM=2 cycles=3\n"
            # Inspect output before delivering the next step. No temporary
            # U+FFFD for a split code point, but preserve a final partial one.
            suffix = ("X", "X", "X", "X雪", "X雪\ufffd")[i]
            assert out.getvalue() == "A" + suffix

    with redirect_stdout(out):
        assert stream_tokens(steps(), log, Bytes(), [65], len(ids), 0) == ids
    assert out.getvalue() == "AX雪\ufffd\n" and "Loaded SM" in log.getvalue()
    for bad in ("Step 1 id=7 GEMM=1\n", "Step 0 id=1024 GEMM=1\n"):
        with redirect_stdout(io.StringIO()):
            try:
                stream_tokens([bad], log, None, [], 1, 0)
            except ValueError:
                continue
            raise AssertionError("accepted an invalid step or token")


def check(model, out):
    def generate(*args, stdin="", error=None):
        cmd = [sys.executable, INFER, "--no-build", "--model", model,
               "--tokens", "1", "--output", out, *args]
        before = set(out.iterdir())
        p = subprocess.run(cmd, input=stdin, text=True, capture_output=True)
        if error:
            if p.returncode != 2 or error not in p.stderr:
                raise AssertionError((p.returncode, p.stderr))
            return
        if p.returncode:
            raise AssertionError(p.stderr)
        directory, = set(out.iterdir()) - before
        data = json.loads((directory / "result.json").read_text())
        if "--stream" in args:
            expected = (" ".join(map(str, data["generated_ids"]))
                        if "--fixture" in args else data["text"])
            assert p.stdout == expected + "\n" and not p.stderr, (p.stdout, p.stderr)
            assert "Step 0 id=" in (directory / "run.log").read_text()
            if "--verify" in args:
                assert "PASS" in (directory / "verify.log").read_text()
        else:
            assert str(directory) in p.stdout
        return data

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
    if a["generated_ids"] != b["generated_ids"] or b["attention"] != "history":
        raise AssertionError("seeded sampling differs across attention modes")
    if (a["ops"], b["ops"]) != ("single", "columns"):
        raise AssertionError("operator mode differs from request")
    assert b["norm"] == "strict" and not b["extra_fadd"]
    assert b["schedule"] == "pipeline"
    for schedule in ("batch", "immediate"):
        other = generate(*options, "--schedule", schedule)
        assert other["schedule"] == schedule and other["generated_ids"] == b["generated_ids"]
    tree = generate(*options, "--norm", "tree", "--verify")
    fast = generate(*options, "--norm", "fast", "--verify")
    assert tree["norm"] == "tree" and fast["norm"] == "fast"
    assert tree["generated_ids"] == fast["generated_ids"]
    generate(*options, "--ops", "dual", "--norm", "fast", error="--ops fused")
    generate(*options, "--extra-fadd", error="--backend rtl")
    generate(*options, "--div-slots", "4", error="--backend rtl")
    assert b["div_slots"] == 2
    streamed = generate(*options, "--stream", "--char-delay-ms", "0", "--verify")
    assert streamed["generated_ids"] == b["generated_ids"] and streamed["stream"]
    mixed = generate(*options, "--stream", "--char-delay-ms", "0", "--display", "overlap")
    assert mixed["text"] == streamed["text"] and mixed["display"] == "overlap"
    generate("--stream", stdin="故事💻\n")
    generate("--stream", "--fixture", "--tokens", "2", "--char-delay-ms", "0")
    generate("--stream", "--char-delay-ms", "-1", error="char-delay-ms")
    generate("--prompt", "Once", "--temperature", "nan", error="temperature")
    generate("--prompt", "Once", "--top-p", "0.9", error="top-p")
    generate("--prompt", "Once", "--attention", "invalid", error="--attention")
    generate("--prompt", "Once", "--ops", "invalid", error="--ops")
    generate("--prompt", "  ", error="提示词不能为空")
    generate("--prompt", " Once" * 129, error="不能超过")
    generate("--prompt", "Once", "--tokens", "0", error="生成数应为正")
    generate("--prompt", "Once", "--fixture", error="--fixture")
    print("PASS text, UTF-8 file, stdin, streaming, fixture and invalid requests")


if __name__ == "__main__":
    check_incremental_decode()
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(sys.argv[1]).resolve(), Path(tmp))
