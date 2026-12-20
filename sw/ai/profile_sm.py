"""Account for every RTL cycle from image upload through the last logit."""
import argparse
import collections
import csv
import json
from pathlib import Path
import re


def profile(directory):
    preset, steps, *prompt = (directory / "sm-request.txt").read_text().split()
    layers, heads = {"v1": (4, 4), "debug": (1, 2)}[preset]
    plan = ["embed"]
    for layer in range(layers):
        for name in ("qkv", "out", "up", "down"):
            if name in ("qkv", "up"):
                plan.append("norm")
            plan.extend(["quant", f"blocks.{layer}.{name}", "post"])
            if name == "qkv":
                plan.extend(["attention"] * heads)
            if name == "up":
                plan.append("gelu")
    plan.extend(["norm", "quant", "embedding", "post"])

    perf = (directory / "perf.log").read_text().split("=== RTL PERF")[-1]
    if "| tinygpt-sm |" not in perf or "| exit=0 " not in perf or "AXI vs RTL: OK" not in perf:
        raise ValueError("RTL status or AXI counters failed")
    total, setup, work = map(int, re.search(r"cycles: total=(\d+) setup=(\d+) work=(\d+)", perf).groups())
    log = (directory / "run.log").read_text()
    load = int(re.search(r"Loaded SM image and model, cycles=(\d+)", log)[1])
    reported = re.findall(r"Step (\d+) id=(\d+) GEMM=(\d+) SM=(\d+) cycles=(\d+)", log)
    ids = (directory / "device/ids.txt").read_text().split()
    with (directory / "device/operations.tsv").open() as stream:
        ops = list(csv.DictReader(stream, delimiter="\t"))
    count = int(steps)
    if len(ops) != count * len(plan) or len(reported) != count or len(ids) != count:
        raise ValueError("incomplete SM trace")
    projections = 4 * layers + 1
    launches = len(plan) - projections
    by_op = collections.Counter()
    cycles = []
    position = 0
    for i, fields in enumerate(reported):
        step, token, gemm, sm, elapsed = map(int, fields)
        if (step, token, gemm, sm) != (i, int(ids[i]), (i+1)*projections, (i+1)*launches):
            raise ValueError(f"step {i} counters or ID mismatch")
        rows = len(prompt) if i == 0 else 1
        # One testbench poke per new token. Logits are read with peek.
        cost = rows
        for j, name in enumerate(plan):
            op = ops[i*len(plan)+j]
            ticks = int(op["cycles"])
            if int(op["position"]) != position or op["op"] != name or ticks <= 0:
                raise ValueError(f"step {i} expected {name} at position {position}")
            by_op["gemm" if name.startswith("blocks.") or name == "embedding" else name] += ticks
            cost += ticks
        if cost != elapsed:
            raise ValueError(f"step {i} cycle mismatch")
        cycles.append(cost)
        position += rows
    if total != setup + work or work != load + sum(cycles):
        raise ValueError("unaccounted RTL cycles")
    return dict(total_cycles=total, setup_cycles=setup, load_cycles=load,
                prefill_cycles=cycles[0], decode_cycles=cycles[1:],
                decode_mean_cycles=sum(cycles[1:])/(count-1) if count > 1 else None,
                gemm_commands=count*projections, sm_launches=count*launches,
                token_write_cycles=position, operator_cycles=by_op)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    print(json.dumps(profile(parser.parse_args().directory), indent=2))
