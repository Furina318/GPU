"""Compare an online SoC generation with the separately exported W8A8 traces."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path


def rows(path):
    with path.open() as file:
        return list(csv.DictReader(file, delimiter="\t"))


def require(condition, context):
    if not condition:
        raise ValueError(f"RTL difference: {context}")


def profile(commands):
    """Accumulate counters before computing utilization, including partial tiles."""
    counters = {key: sum(int(cmd[key]) for cmd in commands)
                for key in ("cycles", "input_B", "read_B", "write_B", "busy", "mac_cycles", "macs")}
    counters["lane_pct"] = 100*counters["macs"]/(64*counters["mac_cycles"])
    counters["busy_pct_used"] = 100*counters["macs"]/(64*counters["busy"])
    return counters


def check(directory, fixed_array=False):
    dest = directory / "rtl"
    meta = json.loads((directory / "manifest.json").read_text())
    count = meta["steps"]
    layers = meta["layers"]
    for name, expected in meta["sha256"].items():
        require(hashlib.sha256((directory / name).read_bytes()).hexdigest() == expected,
                f"reference checksum {name}")
    ids = list(map(int, (directory / "request.txt").read_text().split()[1:]))
    require(ids == meta["input_ids"], "prompt")
    steps = rows(dest / "steps.tsv")
    ref_steps = rows(directory / "tokens.tsv")
    require(len(steps) == len(ref_steps) == count, "steps")
    for i, (step, ref) in enumerate(zip(steps, ref_steps)):
        require(int(step["step"]) == i and step["id"] == ref["w8a8"] == ref["simu"], f"token {i}")
        for key in ("host_us", "sim_us", "check_us"):
            value = float(step[key])
            require(math.isfinite(value) and value >= 0, f"step {i} {key}")
    for name in ["kv", "logits"] + [f"layer{i}" for i in range(layers)]:
        actual = (dest / f"{name}.f32").read_bytes()
        for source in ("w8a8", "simu"):
            require(actual == (directory / f"{source}.{name}.f32").read_bytes(), f"{source} {name}")

    report, = rows(dest / "run.tsv")
    commands = rows(dest / "commands.tsv")
    golden = rows(directory / "commands.tsv")
    sums = (dest / "results.i32").read_bytes()
    expected_sums = (directory / "simu.results.i32").read_bytes()
    require(len(commands) == len(golden) == int(report["commands"]) == count*(4*layers+1), "commands")
    require(int(report["context"]) == len(ids)+count-1, "KV length")
    require(int(report["load_cycles"])*4 == (layers*12*meta["width"] + meta["vocab"])*meta["width"],
            "weight upload")
    writes = 0
    by_step = [[] for _ in steps]
    for i, (cmd, ref) in enumerate(zip(commands, golden)):
        require(all(cmd[key] == v for key, v in ref.items()), f"descriptor {i+1}")
        m, k, n = int(cmd["word5"]) & 65535, int(cmd["word6"]), int(cmd["word5"]) >> 16
        # The two model configs have K <= 512 and compact 4-byte aligned rows.
        # A stays resident between N tiles. Reload W once per 8-row M tile.
        rd, wr = m*k + ((m+7)//8)*n*k, 4*m*n
        clocks = ((m+7)//8)*((n+7)//8)*k
        if m == 1 and not fixed_array:
            clocks //= 8  # Both configurations use aligned, transposed weights.
        region = slice(writes, writes+wr)
        require(sums[region] == expected_sums[region], f"command {i+1} {cmd['weight']} INT32")
        for key, value in dict(input_B=m*k, output_B=wr, read_B=rd, write_B=wr,
                               macs=m*n*k, mac_cycles=clocks).items():
            require(int(cmd[key]) == value, f"command {i+1} {key}")
        require(clocks <= int(cmd["busy"]) <= int(cmd["cycles"]), f"command {i+1} duration")
        require(int(cmd["step"]) == i//(4*layers+1), f"command {i+1} step")
        writes += wr
        by_step[int(cmd["step"])].append(cmd)
    profiles = [profile(group) for group in by_step]
    cycles = [p["cycles"] for p in profiles]
    require(cycles == [int(s["cycles"]) for s in steps], "step cycles")
    require(len(sums) == len(expected_sums) == writes, "integer outputs")
    perf = (dest / "perf.log").read_text().split("=== RTL PERF")[-1]
    require("| tinygpt |" in perf and "| exit=0 " in perf and "AXI vs RTL: OK" in perf,
            "simulation status or AXI")
    aggregate = profile(commands)
    require("gemm: busy={busy} mac_cycles={mac_cycles} macs={macs} ".format(**aggregate) in perf,
            "RTL counters")
    buses = [line.split() for line in perf.splitlines() if line.startswith(("A/GEMM ", "B/GEMV ", "B/weights "))]
    require([sum(int(bus[i]) for bus in buses) for i in (3,4)] == [aggregate["read_B"], writes],
            "GEMM bus totals")
    timing, = [line.split() for line in perf.splitlines() if line.startswith("cycles: ")]
    totals = dict(field.split("=") for field in timing[1:])
    aggregate["projection_cycles"] = aggregate.pop("cycles")
    stats = dict(tokens=[int(s["id"]) for s in steps], commands=len(commands),
                 int32_elements=writes//4, load_cycles=int(report["load_cycles"]),
                 load_us=float(report["load_us"]), total_cycles=int(totals["total"]),
                 prefill_cycles=cycles[0], decode_mean_cycles=sum(cycles[1:])/(count-1),
                 host_us=sum(float(s["host_us"]) for s in steps),
                 sim_us=sum(float(s["sim_us"]) for s in steps),
                 check_us=sum(float(s["check_us"]) for s in steps), **aggregate)
    (dest / "summary.json").write_text(json.dumps(dict(stats, by_step=profiles), indent=2)+"\n")
    print("PASS", directory.name, stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--fixed-array", action="store_true", help="verify pre-GEMV archived traces")
    args = parser.parse_args()
    check(args.directory, args.fixed_array)
