"""Account for every RTL cycle from image upload through the last logit."""
import argparse
import collections
import csv
import json
from pathlib import Path
import re
from display import CLEAR, FRAME, HEIGHT, WIDTH


ATTENTION_MODES = ("serial", "reuse", "multi", "heads", "dual", "history")
NORM_MODES = ("strict", "tree", "fast")
OP_MODES = ("single", "gelu", "multi", "dual", "fused", "columns")


def attention_plan(mode, heads, rows, slots=4, position=0):
    if mode in ("serial", "reuse"):
        return [("attention", 1)] * heads
    if mode == "multi":
        return [("attention", heads)]
    if mode == "history" and heads == 4 and rows == 1 and position >= 16:
        return [("score_half", 2*heads), ("gather_scores", slots + heads//2)]
    if mode in ("dual", "history") and rows > 1:
        return [("append_kv", slots + heads), ("attention", slots + heads)]
    if mode in ("dual", "heads", "history"):
        return [("attention", slots + heads//2)]
    raise ValueError(f"invalid attention mode {mode}")


def step_plan(layers, heads, rows, mode, slots, ops="single", position=0, norm="strict", fused_gelu=True):
    width = {1: 32, 4: 128}[layers]
    limit = {"single": 1, "gelu": 1, "multi": slots, "dual": slots*2, "fused": slots*2, "columns": slots*2}[ops]
    columns = ops == "columns" and width == 128 and rows == 1 and slots == 4
    row_warps = min(rows, limit)
    channels = {"qkv": 3*width, "out": width, "up": 4*width, "down": width}

    def groups(n, cap):
        return max(w for w in range(1, cap+1) if n % (8*w) == 0)

    def norm_pack(n):
        if ops in ("fused", "columns") and width == 128 and n == 1:
            if norm != "strict":
                return [("norm_tree", 4 if norm == "fast" else 1)]
            return [("norm_quant", 1)]
        return [("norm", min(n, limit)), ("quant", min(n, limit))]

    plan = [("embed", 1)]
    for layer in range(layers):
        for name in ("qkv", "out", "up", "down"):
            if name in ("qkv", "up"):
                plan.extend(norm_pack(rows))
            elif columns:
                plan.append(("quant_columns", 8 if name == "down" else 4))
            else:
                plan.append(("quant", row_warps))
            if name == "up" and columns and fused_gelu:
                plan.extend([(f"blocks.{layer}.up", 0), ("post_gelu", 8)])
                continue
            plan.extend([(f"blocks.{layer}.{name}", 0),
                         ("post", groups(channels[name], limit))])
            if name == "qkv":
                plan.extend(attention_plan(mode, heads, rows, slots, position))
            if name == "up":
                plan.append(("peak_gelu" if columns else "gelu", groups(rows*4*width, 2*slots if ops == "gelu" else limit)))
    plan.extend(norm_pack(1))
    plan.extend([("embedding", 0), ("post", groups(1024, limit))])
    return plan


def sm_counters(perf):
    """Barrier and FP wait count warp cycles, while LSU and active count SM cycles."""
    counters = {}
    for line in perf.splitlines():
        if line.startswith(("SM0 ", "SM1 ")):
            sm, cycles, _, warps, bar, lsu, fp, _, wait, *_ = line.split()
            counters[sm] = dict(active=int(cycles), warp_cycles=int(warps), barrier=int(bar),
                                lsu=int(lsu), fp_issue=int(fp), fp_wait=int(wait))
        elif line.startswith(("A/SM0 ", "A/SM1 ")):
            bus, _, _, read, write, *_ = line.split()
            counters[bus[2:]].update(read_B=int(read), write_B=int(write))
    return counters


def matrix_bytes(layers, width, rows):
    """Bytes transferred by the compact qkv/out/up/down and last-row head."""
    # Each 8-row tile reloads the 12*d*d weight bytes once per layer.
    # A inputs total 7*d, and the four C outputs total 9*d INT32s per row.
    tiles = (rows + 7) // 8
    reads = layers * (rows*7*width + tiles*12*width*width) + 1025*width
    writes = 4 * (layers*rows*9*width + 1024)
    return reads, writes


def profile(directory):
    preset, steps, *prompt = (directory / "sm-request.txt").read_text().split()
    legacy = not prompt[0].startswith("@")
    mode = "serial" if legacy else prompt.pop(0)[1:]
    op_mode = prompt.pop(0)[1:] if prompt[0].startswith("+") else "single"
    norm = prompt.pop(0)[1:] if prompt[0].startswith("/") else "strict"
    if norm not in NORM_MODES or (norm != "strict" and (preset != "v1" or op_mode not in ("fused", "columns"))):
        raise ValueError("invalid LayerNorm mode")
    if op_mode not in OP_MODES:
        raise ValueError("invalid operator mode")
    layers, heads = {"v1": (4, 4), "debug": (1, 2)}[preset]
    perf = (directory / "perf.log").read_text().split("=== RTL PERF")[-1]
    if "| tinygpt-sm |" not in perf or "| exit=0 " not in perf or "AXI vs RTL: OK" not in perf:
        raise ValueError("RTL status or AXI counters failed")
    total, setup, work = map(int, re.search(r"cycles: total=(\d+) setup=(\d+) work=(\d+)", perf).groups())
    counters = sm_counters(perf)
    gemm_ports = {}
    for line in perf.splitlines():
        if line.startswith(("A/GEMM ", "B/GEMV ", "B/weights ")):
            port, ar, aw, rd, wr, *_ = line.split()
            gemm_ports[port] = dict(ar=int(ar), aw=int(aw), read_B=int(rd), write_B=int(wr))
    for sm in ("SM0", "SM1"):
        expected = sm == "SM0" or mode in ("dual", "heads", "history") or op_mode in ("dual", "gelu", "fused", "columns")
        stats = counters.get(sm, {})
        if any(key not in stats or bool(stats[key]) != expected
               for key in ("active", "fp_issue", "read_B", "write_B")):
            raise ValueError(f"{sm} activity, FP issue or traffic does not match {mode}/{op_mode}")
    log = (directory / "run.log").read_text()
    load = int(re.search(r"Loaded SM image and model, cycles=(\d+)", log)[1])
    slots = re.search(r"warp_slots=(\d+)", log)
    slots = int(slots[1]) if slots else 4
    reported = re.findall(r"Step (\d+) id=(\d+) GEMM=(\d+) SM=(\d+) cycles=(\d+)", log)
    ids = (directory / "device/ids.txt").read_text().split()
    with (directory / "device/operations.tsv").open() as stream:
        ops = list(csv.DictReader(stream, delimiter="\t"))
    fused_gelu = not any(op["op"] == "peak_gelu" for op in ops)  # pre-fusion logs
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
        for name, warps in step_plan(layers, heads, rows, mode, slots, op_mode, position, norm, fused_gelu):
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
            if name in ("attention", "append_kv", "score_half", "gather_scores"):
                attn_ticks += ticks
            cost += ticks
        if (step, token, gemm, sm) != (i, int(ids[i]), projections, launches):
            raise ValueError(f"step {i} counters or ID mismatch")
        if cost != elapsed:
            raise ValueError(f"step {i} cycle mismatch")
        cycles.append(cost)
        attention.append(attn_ticks)
        position += rows
    # Intermediate BLITs are charged once, inside the next embed. Only
    # the last frame runs after the final Step, with no following SM work.
    display = {}
    tail = 0
    if (directory/"display.bin").exists():
        frames = [m for line in log.splitlines() if (m := FRAME.fullmatch(line))]
        if [(int(m[1]), m[2]) for m in frames] != list(enumerate(ids)):
            raise ValueError("missing or out-of-order 2D frames")
        drains = re.findall(r"Display tail cycles=(\d+)", log)
        if len(drains) != 1 or not int(drains[0]):
            raise ValueError("missing 2D drain")
        tail = int(drains[0])
        busy, overlap = map(int, re.search(r"gfx2d=(\d+) overlap=(\d+)", perf).groups())
        bus = next(line.split() for line in perf.splitlines() if line.startswith("B/2D "))
        pixel_bytes = sum(len(m[5])//2 * 8 * 4 for m in frames)
        clear_bytes = sum((HEIGHT-int(m[1]))*WIDTH*4 for line in log.splitlines()
                          if (m := CLEAR.fullmatch(line)))
        if not busy or int(bus[3]) != pixel_bytes or int(bus[4]) != pixel_bytes + clear_bytes:
            raise ValueError("2D traffic does not match dirty rectangles")
        display = dict(frames=count, tail_cycles=tail, busy_cycles=busy,
                       overlap_cycles=overlap, read_B=int(bus[3]), write_B=int(bus[4]))
    if index != len(ops) or total != setup + work or work != load + sum(cycles) + tail:
        raise ValueError("unaccounted RTL operations or cycles")
    if gemm_ports.keys() & {"B/GEMV", "B/weights"}:
        width = {1: 32, 4: 128}[layers]
        prefill = matrix_bytes(layers, width, len(prompt))
        decode = matrix_bytes(layers, width, 1)
        for i, key in enumerate(("read_B", "write_B")):
            expected = prefill[i] + (count-1)*decode[i]
            if sum(port[key] for port in gemm_ports.values()) != expected:
                raise ValueError(f"matrix DMA {key} mismatch, expected {expected}")
    return dict(total_cycles=total, setup_cycles=setup, load_cycles=load,
                prefill_cycles=cycles[0], decode_cycles=cycles[1:],
                decode_mean_cycles=sum(cycles[1:])/(count-1) if count > 1 else None,
                gemm_commands=projections, sm_launches=launches, sm_counters=counters,
                gemm_ports=gemm_ports, display=display,
                attention_mode=mode, op_mode=op_mode, norm_mode=norm, attention_cycles=sum(attention),
                attention_by_step=attention, token_write_cycles=position, operator_cycles=by_op)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    print(json.dumps(profile(parser.parse_args().directory), indent=2))
