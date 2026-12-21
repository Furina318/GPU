#!/usr/bin/env python3
"""Generate from a text prompt or an exported test case using the real SM image."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from profile_sm import ATTENTION_MODES, OP_MODES, profile

HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"
SIM = HERE.parent.parent / "sim/simulator/build/tinygpt-run"
RTL = HERE.parent.parent / "sim/run-sim/build/ai/run_sim"


def tokenizer_for(model):
    try:
        from tokenizers import Tokenizer
    except ImportError:
        python = BUILD / "venv/bin/python"
        if python.is_file() and Path(sys.prefix).resolve() != python.parent.parent.resolve():
            os.execv(python, [str(python), *sys.argv])
        raise ValueError("未安装 tokenizers，请先运行 make -C sw/ai setup-infer") from None
    return Tokenizer.from_file(str(model / "tokenizer.json"))


def request(args):
    model = args.model.resolve()
    manifest = model / "manifest.json"
    if not manifest.is_file():
        raise ValueError(f"{manifest} 不存在。先用 make -C sw/ai export 导出模型，或用 --model 指定导出目录")
    meta = json.loads(manifest.read_text())
    presets = {32: ("debug", 16), 128: ("v1", 128)}
    if meta.get("width") not in presets or meta.get("context") != presets[meta["width"]][1]:
        raise ValueError("仅支持已导出的 debug 和 v1 模型")
    for name in ["weights.f32"] + ([] if args.fixture else ["tokenizer.json"]):
        if name not in meta["sha256"]:
            raise ValueError(f"模型缺少 {name}，文本推理需要训练后导出的目录")
        if hashlib.sha256((model/name).read_bytes()).hexdigest() != meta["sha256"][name]:
            raise ValueError(f"模型文件校验失败 {name}")
    tokenizer = prompt = None
    if args.fixture:
        ids = meta["input_ids"]
    else:
        tokenizer = tokenizer_for(model)
        if args.prompt_file:
            prompt = args.prompt_file.read_text(encoding="utf-8")
        elif args.prompt is not None:
            prompt = args.prompt
        else:
            prompt = input("提示词 > ")
        if not prompt.strip():
            raise ValueError("提示词不能为空")
        ids = tokenizer.encode(prompt, add_special_tokens=False).ids
    steps = meta["steps"] if args.tokens is None else args.tokens
    if steps < 1 or not ids or len(ids) + steps - 1 > meta["context"]:
        raise ValueError(f"输入 {len(ids)} 个 token，生成 {steps} 个。生成数应为正，输入数 + 生成数 − 1 不能超过 {meta['context']}")
    preset, _ = presets[meta["width"]]
    return model, preset, ids, steps, tokenizer, prompt


def run(args):
    if not math.isfinite(args.temperature) or args.temperature < 0:
        raise ValueError("temperature 应为有限非负数")
    if not 0 < args.top_p <= 1 or (args.temperature == 0 and args.top_p != 1):
        raise ValueError("top-p 范围为 (0,1]，截断采样需指定正的 temperature")
    if not 0 <= args.seed < 2**32 or not 0 <= args.no_repeat_ngram <= 128:
        raise ValueError("seed 应为 32 位无符号数，no-repeat-ngram 范围为 0 到 128")
    model, preset, ids, steps, tokenizer, prompt = request(args)
    if not args.no_build:
        subprocess.run(["make", "-s", "--no-print-directory", "-C", HERE, args.backend], check=True)
    args.output.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix=args.backend+"-", dir=args.output)).resolve()
    print(f"本次目录 {directory}", flush=True)
    (directory/"weights.f32").symlink_to(model/"weights.f32")
    shutil.copyfile(BUILD/"sm.bin", directory/"sm.bin")
    request_words = [preset, steps, "@"+args.attention, "+"+args.ops, *ids]
    (directory/"sm-request.txt").write_text(" ".join(map(str, request_words))+"\n")
    sampling = dict(temperature=args.temperature, top_p=args.top_p, seed=args.seed,
                    no_repeat_ngram=args.no_repeat_ngram)
    if args.temperature or args.no_repeat_ngram:
        (directory/"sampling.txt").write_text(" ".join(map(str, sampling.values()))+"\n")
    if args.backend == "sim":
        command = [SIM, "record" if args.verify else "sim", directory]
    else:
        command = [RTL, "--tinygpt-sm", directory, "--max-cycles", "100000000",
                   "--perf-log", directory/"perf.log"]
        if not args.verify:
            command.append("--no-check")
    start = time.monotonic()
    with (directory/"run.log").open("w") as log:
        if args.backend == "rtl":
            print("正在逐周期仿真，首个 token 需要等待完整预填充。", flush=True)
            with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as proc:
                for line in proc.stdout:
                    log.write(line)
                    log.flush()
                    if line.startswith(("Loaded SM", "Step ")):
                        print(line, end="", flush=True)
                if proc.wait():
                    raise ValueError(f"RTL 仿真失败，详见 {directory/'run.log'}")
        else:
            subprocess.run(command, check=True, stdout=log)
    elapsed = time.monotonic()-start
    timing = profile(directory) if args.backend == "rtl" else None
    if args.verify:
        subprocess.run([SIM, "check", directory], check=True)
    result = [int(v) for v in (directory/"device/ids.txt").read_text().split()]
    if len(result) != steps:
        raise ValueError("生成 ID 数量不符")
    data = dict(backend=args.backend, attention=args.attention, ops=args.ops, sampling=sampling,
                model=str(model), prompt=prompt, input_ids=ids,
                generated_ids=result, elapsed_seconds=elapsed, verified=args.verify)
    if timing:
        data["rtl"] = timing
    if tokenizer:
        data["continuation"] = tokenizer.decode(result, skip_special_tokens=False)
        data["text"] = tokenizer.decode(ids+result, skip_special_tokens=False)
        print(data["text"])
    else:
        print("生成 ID", *result)
    (directory/"result.json").write_text(json.dumps(data, ensure_ascii=False, indent=2)+"\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--prompt", help="输入文本，省略时从终端读取一行")
    source.add_argument("--prompt-file", type=Path, help="读取 UTF-8 文件，保留换行")
    source.add_argument("--fixture", action="store_true", help="使用模型目录中的固定输入 ID")
    parser.add_argument("--tokens", type=int, help="新 token 数，默认 16，debug 默认 2")
    parser.add_argument("--attention", choices=ATTENTION_MODES, default="dual",
                        help="注意力执行方式，默认双 SM 分头，预填充另按行分工")
    parser.add_argument("--ops", choices=OP_MODES, default="dual",
                        help="LayerNorm、激活量化、投影还原和 GELU 的并行方式")
    parser.add_argument("--temperature", type=float, default=0.0, help="温度，默认 0 为贪心解码")
    parser.add_argument("--top-p", type=float, default=1.0, help="按累计概率保留候选，需正温度")
    parser.add_argument("--seed", type=int, default=42, help="随机采样种子")
    parser.add_argument("--no-repeat-ngram", type=int, default=0,
                        help="禁止重复连续 N 个 token，含提示词，默认 0 关闭")
    parser.add_argument("--model", type=Path, default=BUILD/"run/prompt0")
    parser.add_argument("--backend", choices=("sim", "rtl"), default="sim",
                        help="sim 执行 SM 指令模拟器，rtl 执行逐周期 SoC 仿真")
    parser.add_argument("--verify", action="store_true", help="保存整数和中间状态，生成后与独立主机参考逐项核对")
    parser.add_argument("--output", type=Path, default=BUILD/"inference", help="请求子目录的父目录")
    parser.add_argument("--no-build", action="store_true", help="使用已编译的镜像和后端")
    try:
        run(parser.parse_args())
    except (OSError, ValueError, KeyError, EOFError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
