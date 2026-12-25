"""Compare shared-memory and register reductions on identical TinyGPT inputs."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from infer import BUILD, RTL, SIM
from profile_sm import profile

HERE = Path(__file__).resolve().parent


def run(args, directory, shared):
    directory.mkdir(parents=True, exist_ok=True)
    preset, *ids = (args.model / "request.txt").read_text().split()
    request = [preset, str(args.steps), "@dual", "+dual", *ids]
    (directory / "sm-request.txt").write_text(" ".join(request) + "\n")
    shutil.copyfile(args.model / "weights.f32", directory / "weights.f32")
    source = directory / "tinygpt.S"
    with source.open("w") as out:
        subprocess.run(["cpp", "-P", "-x", "assembler-with-cpp",
                        *(["-DTINYAI_SHARED_REDUCE"] if shared else []),
                        HERE / "sm/tinygpt.S"], stdout=out, check=True)
    subprocess.run([sys.executable, HERE.parent / "assembly.py", source,
                    "--format", "image", "-o", directory / "sm.bin"], check=True)
    command = ([args.rtl, "--tinygpt-sm", directory, "--perf-log", directory / "perf.log",
                "--max-cycles", "100000000"] if args.rtl else [SIM, "record", directory])
    log = subprocess.check_output(command, text=True)
    (directory / "run.log").write_text(log)
    subprocess.run([SIM, "check", directory], check=True)
    if args.rtl:
        counters = profile(directory)
        return {"cycles": sum(counters["operator_cycles"].values())}
    line = next(s for s in log.splitlines() if s.startswith("Warp instructions "))
    return {k: int(v) for k, v in (t.split("=") for t in line.split()[2:])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, default=HERE / "build/run/prompt0")
    parser.add_argument("--steps", type=int, default=2)
    parser.add_argument("--rtl", nargs="?", type=Path, const=RTL, metavar="BINARY")
    args = parser.parse_args()
    parent = BUILD / "bench-warp"
    parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="rtl-" if args.rtl else "sim-", dir=parent))
    print(root, flush=True)
    before = run(args, root / "shared", True)
    after = run(args, root / "warp", False)
    for name in ("ids.txt", "results.i32", "kv.f32", "hidden.f32", "logits.f32"):
        if (root / "shared/device" / name).read_bytes() != (root / "warp/device" / name).read_bytes():
            raise RuntimeError(f"A/B mismatch in {name}")
    for key, value in before.items():
        print(f"{key:16} {value:10} -> {after[key]:10}")
    if not args.rtl:
        for key in ("reduce.add.f32", "reduce.max.f32", "shfl.idx"):
            if before[key] or not after[key]:
                raise RuntimeError(f"unexpected use of {key}")
        if after["ld.s"] + after["st.s"] >= before["ld.s"] + before["st.s"]:
            raise RuntimeError("shared instructions did not decrease")
    metric = "cycles" if args.rtl else "issued"
    if after[metric] >= before[metric]:
        raise RuntimeError(f"no reduction in {metric}")
    print(f"PASS {metric} saved {1 - after[metric] / before[metric]:.2%}")


if __name__ == "__main__":
    main()
