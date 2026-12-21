"""Account for every RTL cycle from image upload through the last logit."""
import argparse
import collections
import csv
import json
from pathlib import Path
import re


ATTENTION_MODES = ("serial", "reuse", "multi", "heads", "dual")
OP_MODES = ("single", "gelu", "multi", "dual")


def attention_plan(mode, heads, rows, slots=4):
    if mode in ("serial", "reuse"):
        return [("attention", 1)] * heads
    if mode == "multi":
        return [("attention", heads)]
    if mode == "dual" and rows > 1:
        return [("append_kv", slots + heads), ("attention", slots + heads)]
    if mode in ("dual", "heads"):
        return [("attention", slots + heads//2)]
    raise ValueError(f"invalid attention mode {mode}")


def step_plan(layers, heads, rows, mode, slots, ops="single"):
    width = {1: 32, 4: 128}[layers]
    limit = {"single": 1, "gelu": 1, "multi": slots, "dual": slots*2}[ops]
    row_warps = min(rows, limit)
    channels = {"qkv": 3*width, "out": width, "up": 4*width, "down": width}

    def groups(n, cap):
        return max(w for w in range(1, cap+1) if n % (8*w) == 0)

    plan = [("embed", 1)]
    for layer in range(layers):
        for name in ("qkv", "out", "up", "down"):
            if name in ("qkv", "up"):
                plan.append(("norm", row_warps))
            plan.extend([("quant", row_warps), (f"blocks.{layer}.{name}", 0),
                         ("post", groups(channels[name], limit))])
            if name == "qkv":
                plan.extend(attention_plan(mode, heads, rows, slots))
            if name == "up":
                plan.append(("gelu", groups(rows*4*width, 2*slots if ops == "gelu" else limit)))
    plan.extend([("norm", 1), ("quant", 1), ("embedding", 0), ("post", groups(1024, limit))])
    return plan


def profile(directory):
    preset, steps, *prompt = (directory / "sm-request.txt").read_text().split()
    legacy = not prompt[0].startswith("@")
    mode = "serial" if legacy else prompt.pop(0)[1:]
    op_mode = prompt.pop(0)[1:] if prompt[0].startswith("+") else "single"
    if op_mode not in OP_MODES:
        raise ValueError("invalid operator mode")
    layers, heads = {"v1": (4, 4), "debug": (1, 2)}[preset]
    perf = (directory / "perf.log").read_text().split("=== RTL PERF")[-1]
    if "| tinygpt-sm |" not in perf or "| exit=0 " not in perf or "AXI vs RTL: OK" not in perf:
        raise ValueError("RTL status or AXI counters failed")
    total, setup, work = map(int, re.search(r"cycles: total=(\d+) setup=(\d+) work=(\d+)", perf).groups())
    counters = {}
    for line in perf.splitlines():
        if line.startswith(("SM0 ", "SM1 ")):
            sm, cycles, _, _, _, _, fp, *_ = line.split()
            counters[sm] = {"active": int(cycles), "fp_issue": int(fp)}
        elif line.startswith(("A/SM0 ", "A/SM1 ")):
            bus, _, _, read, write, *_ = line.split()
            counters[bus[2:]].update(read_B=int(read), write_B=int(write))
    for sm in ("SM0", "SM1"):
        expected = sm == "SM0" or mode in ("dual", "heads") or op_mode in ("dual", "gelu")
        if sm not in counters or len(counters[sm]) != 4 or any(
                bool(n) != expected for n in counters[sm].values()):
            raise ValueError(f"{sm} activity, FP issue or traffic does not match {mode}/{op_mode}")
    log = (directory / "run.log").read_text()
    load = int(re.search(r"Loaded SM image and model, cycles=(\d+)", log)[1])
    slots = re.search(r"warp_slots=(\d+)", log)
    slots = int(slots[1]) if slots else 4
    reported = re.findall(r"Step (\d+) id=(\d+) GEMM=(\d+) SM=(\d+) cycles=(\d+)", log)
    ids = (directory / "device/ids.txt").read_text().split()
    with (directory / "device/operations.tsv").open() as stream:
        ops = list(csv.DictReader(stream, delimiter="\t"))
    count = int(steps)
    if len(reported) != count or len(ids) != count:
        raise ValueError("incomplete SM trace")
    by_op = collections.Counter()
    cycles, attention = [], []
    position = index = projections = launches = 0
    for i, fields in enumerate(reported):
        step, token, gemm, sm, elapsed = map(int, fields)
        rows = len(prompt) if i == 0 else 1
        # One testbench poke per new token. Logits are read with peek.
        cost = rows
        attn_ticks = 0
        for name, warps in step_plan(layers, heads, rows, mode, slots, op_mode):
            if index >= len(ops):
                raise ValueError("truncated operation trace")
            op = ops[index]
            index += 1
            ticks = int(op["cycles"])
            if int(op["position"]) != position or op["op"] != name or ticks <= 0:
                raise ValueError(f"step {i} expected {name} at position {position}")
            if not legacy or "warps" in op:
                if int(op.get("warps", -1)) != warps:
                    raise ValueError(f"step {i} expected {warps} warps at {name}")
            launches += int(warps > 0)
            projections += int(warps == 0)
            by_op[name if warps else "gemm"] += ticks
            if name in ("attention", "append_kv"):
                attn_ticks += ticks
            cost += ticks
        if (step, token, gemm, sm) != (i, int(ids[i]), projections, launches):
            raise ValueError(f"step {i} counters or ID mismatch")
        if cost != elapsed:
            raise ValueError(f"step {i} cycle mismatch")
        cycles.append(cost)
        attention.append(attn_ticks)
        position += rows
    if index != len(ops) or total != setup + work or work != load + sum(cycles):
        raise ValueError("unaccounted RTL operations or cycles")
    return dict(total_cycles=total, setup_cycles=setup, load_cycles=load,
                prefill_cycles=cycles[0], decode_cycles=cycles[1:],
                decode_mean_cycles=sum(cycles[1:])/(count-1) if count > 1 else None,
                gemm_commands=projections, sm_launches=launches, sm_counters=counters,
                attention_mode=mode, op_mode=op_mode, attention_cycles=sum(attention),
                attention_by_step=attention, token_write_cycles=position, operator_cycles=by_op)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    print(json.dumps(profile(parser.parse_args().directory), indent=2))
