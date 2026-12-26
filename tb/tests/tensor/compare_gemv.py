"""Isolate merged reads, vector mode and GEMV load/compute overlap."""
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
    fixed, merged, vector, overlap, wide, pipe, multi = [read(build/f"gemm-{name}.csv")
                                      for name in ("fixed", "merged", "vector", "sweep", "wide", "pipe", "multi")]
    print("M=1        fixed    merged    vector   overlap      wide      pipe    AR before/after    MAC cycles before/after")
    for key, base in fixed.items():
        dma, vec, piped = merged[key], vector[key], overlap[key]
        name, m = key
        for k in ("K", "N", "macs", "read_B", "write_B"):
            if not base[k] == dma[k] == vec[k] == piped[k] == wide[key][k] == pipe[key][k] == multi[key][k]:
                raise ValueError(f"{key} traffic or shape changed at {k}")
        if any(vec[k] != piped[k] for k in ("mac_cycles", "bursts")):
            raise ValueError(f"{key} overlapping changed traffic or arithmetic")
        if base["mac_cycles"] != dma["mac_cycles"] or dma["bursts"] != vec["bursts"]:
            raise ValueError(f"{key} mixed effects")
        if int(dma["busy"]) > int(base["busy"]) or int(dma["bursts"]) > int(base["bursts"]):
            raise ValueError(f"{key} DMA regression")
        if piped["mac_cycles"] != wide[key]["mac_cycles"] or piped["mac_cycles"] != pipe[key]["mac_cycles"]:
            raise ValueError(f"{key} MAC count changed")
        if multi[key]["mac_cycles"] != pipe[key]["mac_cycles"]:
            raise ValueError(f"{key} wide GEMM changed MAC cycles")
        if m == 1:
            if multi[key] != pipe[key]:
                raise ValueError(f"{key} wide GEMM affected GEMV")
            if not int(pipe[key]["busy"]) < int(wide[key]["busy"]) < int(piped["busy"]):
                raise ValueError(f"{key} weight supply or write overlap regression")
            if int(vec["mac_cycles"])*8 != int(dma["mac_cycles"]) or int(vec["busy"]) >= int(dma["busy"]):
                raise ValueError(f"{key} vector regression")
            if int(vec["busy"])-int(piped["busy"]) != int(vec["mac_cycles"]):
                raise ValueError(f"{key} GEMV issue cycles not fully overlapped")
            print(f"{name:8} {base['busy']:>7} {dma['busy']:>9} {vec['busy']:>9} {piped['busy']:>9} "
                  f"{wide[key]['busy']:>9} {pipe[key]['busy']:>9} "
                  f"{base['bursts']:>10}/{dma['bursts']:<8} {base['mac_cycles']:>10}/{vec['mac_cycles']}")
        elif vec != dma or piped != vec or wide[key] != vec or pipe[key] != vec:
            raise ValueError(f"{key} unexpected mode switch")
        elif int(multi[key]["busy"]) >= int(pipe[key]["busy"]):
            raise ValueError(f"{key} wide GEMM did not reduce cycles")
        elif m == 16:
            print(f"{name:8} M=16  B32 {pipe[key]['busy']:>8}  B64 {multi[key]['busy']:>8}")
    print("PASS 45 matched shapes, 7 configurations")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
