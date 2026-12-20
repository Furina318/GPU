"""Check the three RTL sweeps and print bandwidth and compute effects."""
import csv
from pathlib import Path
import sys


def read(path):
    with path.open() as stream:
        rows = list(csv.DictReader(stream))
    result = {(r["name"], int(r["M"])): r for r in rows}
    if len(result) != 45 or len(rows) != 45:
        raise ValueError(f"missing or duplicate shapes in {path}")
    return result


def main(build):
    fixed, merged, dual = [read(build/f"gemm-{name}.csv") for name in ("fixed","merged","sweep")]
    print("M=1        fixed    merged      dual     AR before/after    MAC cycles before/after")
    for key, base in fixed.items():
        dma, vec = merged[key], dual[key]
        name, m = key
        for k in ("K", "N", "macs", "read_B", "write_B"):
            if not base[k] == dma[k] == vec[k]:
                raise ValueError(f"{key} traffic or shape changed at {k}")
        if base["mac_cycles"] != dma["mac_cycles"] or dma["bursts"] != vec["bursts"]:
            raise ValueError(f"{key} mixed effects")
        if int(dma["busy"]) > int(base["busy"]) or int(dma["bursts"]) > int(base["bursts"]):
            raise ValueError(f"{key} DMA regression")
        if m == 1:
            if int(vec["mac_cycles"])*8 != int(dma["mac_cycles"]) or int(vec["busy"]) >= int(dma["busy"]):
                raise ValueError(f"{key} vector regression")
            print(f"{name:8} {base['busy']:>7} {dma['busy']:>9} {vec['busy']:>9} "
                  f"{base['bursts']:>10}/{dma['bursts']:<8} {base['mac_cycles']:>10}/{vec['mac_cycles']}")
        elif vec != dma:
            raise ValueError(f"{key} unexpected mode switch")
    print("PASS 45 matched shapes, 3 configurations")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
