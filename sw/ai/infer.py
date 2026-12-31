#!/usr/bin/env python3
"""Generate from a text prompt or an exported test case using the real SM image."""
import argparse
import functools
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from display import CLEAR, FRAME, check_screen, write_display
from profile_sm import ATTENTION_MODES, NORM_MODES, OP_MODES, profile

HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"
SIM = HERE.parent.parent / "sim/simulator/build/tinygpt-run"
RTL = HERE.parent.parent / "sim/run-sim/build/ai/run_sim"
RTL_ADD = RTL.parent.parent / "ai-add/run_sim"
TINY = HERE.parent.parent / "hw/tiny-rtl/build/tinygpt/tinygpt-zynq"


@functools.lru_cache(maxsize=1)
def tokenizer_for(model):
    try:
        from tokenizers import Tokenizer
    except ImportError:
        python = BUILD / "venv/bin/python"
        if python.is_file() and Path(sys.prefix).resolve() != python.parent.parent.resolve():
            os.execv(python, [str(python), *sys.argv])
        raise ValueError("未安装 tokenizers，请先运行 make -C sw/ai setup-infer") from None
    return Tokenizer.from_file(str(model / "tokenizer.json"))


def load_model(model, *, fixture=False, reuse=False):
    manifest = model / "manifest.json"
    if not manifest.is_file():
        raise ValueError(f"{manifest} 不存在。先用 make -C sw/ai export 导出模型，或用 --model 指定导出目录")
    meta = json.loads(manifest.read_text())
    presets = {32: ("debug", 16), 128: ("v1", 128)}
    if meta.get("width") not in presets or meta.get("context") != presets[meta["width"]][1]:
        raise ValueError("仅支持已导出的 debug 和 v1 模型")
    for name in ["weights.f32"] + ([] if fixture else ["tokenizer.json"]):
        if name not in meta["sha256"]:
            raise ValueError(f"模型缺少 {name}，文本推理需要训练后导出的目录")
        if not reuse and hashlib.sha256((model/name).read_bytes()).hexdigest() != meta["sha256"][name]:
            raise ValueError(f"模型文件校验失败 {name}")
    return meta, presets[meta["width"]][0]


def request(args, *, reuse=False):
    model = args.model.resolve()
    meta, preset = load_model(model, fixture=args.fixture, reuse=reuse)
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
            prompt = input("提示词 > " if not args.stream or sys.stdin.isatty() else "")
        if not prompt.strip():
            raise ValueError("提示词不能为空")
        ids = tokenizer.encode(prompt, add_special_tokens=False).ids
    steps = meta["steps"] if args.tokens is None else args.tokens
    if steps < 1 or not ids or len(ids) + steps - 1 > meta["context"]:
        raise ValueError(f"输入 {len(ids)} 个 token，生成 {steps} 个。生成数应为正，输入数 + 生成数 − 1 不能超过 {meta['context']}")
    return model, preset, ids, steps, tokenizer, prompt


def run_logged(command, path, quiet):
    if not quiet:
        subprocess.run(command, check=True)
        return
    with path.open("w") as log:
        if subprocess.run(command, stdout=log, stderr=subprocess.STDOUT).returncode:
            raise ValueError(f"{command[0]} 执行失败，详见 {path}")


def emit(kind, **data):
    print(json.dumps(dict(event=kind, **data), ensure_ascii=False), flush=True)


def stream_tokens(lines, log, tokenizer, prompt_ids, steps, delay_ms, events=False):
    # ByteLevel tokens can end halfway through UTF-8. Decode the bounded
    # prefix together and hold back ambiguous trailing replacement characters.
    def decode(ids):
        if tokenizer is None:
            return " ".join(map(str, ids))
        return tokenizer.decode(prompt_ids + ids, skip_special_tokens=False)

    generated = []
    shown = decode(generated)
    prefix_size = len(shown)
    if events:
        emit("start", prompt=shown, inputs=len(prompt_ids), steps=steps)
    else:
        print(shown, end="", flush=True)
    for line in lines:
        log.write(line)
        log.flush()
        if events and (clear := CLEAR.fullmatch(line.strip())):
            emit("clear", y=int(clear[1]))
            continue
        frame = FRAME.fullmatch(line.strip())
        if events and frame:
            i, token, x, y, bits = frame.groups()
            emit("frame", index=int(i), token=int(token), x=int(x), y=int(y), bits=bits)
            continue
        match = re.match(r"^Step (\d+) id=(\d+) ", line)
        if not match:
            continue
        step, token = map(int, match.groups())
        if step != len(generated) or step >= steps or token >= 1024:
            raise ValueError("设备输出的步骤或 token ID 无效")
        generated.append(token)
        text = decode(generated)
        if len(generated) < steps:
            text = text[:prefix_size] + text[prefix_size:].rstrip("\ufffd")
        if not text.startswith(shown):
            raise ValueError("流式解码前缀发生变化")
        if events:
            counters = re.search(r"GEMM=(\d+) SM=(\d+) cycles=(\d+)", line)
            if not counters:
                raise ValueError("设备输出缺少执行计数")
            gemm, sm, cycles = map(int, counters.groups())
            emit("token", index=step, token=token, text=text[prefix_size:],
                 gemm=gemm, sm=sm, cycles=cycles)
        else:
            for ch in text[len(shown):]:
                print(ch, end="", flush=True)
                if delay_ms:
                    time.sleep(delay_ms / 1000)
        shown = text
    if not events:
        print(flush=True)
    return generated


class Resident:
    """One backend and one private output directory, reused until EOF."""
    proc = directory = None

    def lines(self, command):
        if self.proc is None:
            self.proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, text=True)
        else:
            self.proc.stdin.write("RUN\n")
            self.proc.stdin.flush()
        for line in self.proc.stdout:
            if line == "Request complete\n":
                return
            yield line
        raise ValueError(f"设备会话提前退出，详见 {self.directory/'run.log'}")

    def close(self):
        if self.proc:
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()


def run(args, session=None):
    if args.screen and args.display == "off":
        raise ValueError("--screen 需要 --display overlap 或 serial")
    if args.events:
        args.stream, args.char_delay_ms = True, 0
    if not math.isfinite(args.char_delay_ms) or args.char_delay_ms < 0:
        raise ValueError("char-delay-ms 应为有限非负数")
    if not math.isfinite(args.temperature) or args.temperature < 0:
        raise ValueError("temperature 应为有限非负数")
    if not 0 < args.top_p <= 1 or (args.temperature == 0 and args.top_p != 1):
        raise ValueError("top-p 范围为 (0,1]，截断采样需指定正的 temperature")
    if not 0 <= args.seed < 2**32 or not 0 <= args.no_repeat_ngram <= 128:
        raise ValueError("seed 应为 32 位无符号数，no-repeat-ngram 范围为 0 到 128")
    if (args.extra_fadd or args.div_slots != 2) and args.backend != "rtl":
        raise ValueError("--extra-fadd 和非默认 --div-slots 需要 --backend rtl")
    reuse = session is not None and session.directory is not None
    model, preset, ids, steps, tokenizer, prompt = request(args, reuse=reuse)
    if args.norm != "strict" and (preset != "v1" or args.ops not in ("fused", "columns")):
        raise ValueError("tree 和 fast 只适用于 v1 的单行融合路径，请使用 --ops fused 或 columns")
    args.output.mkdir(parents=True, exist_ok=True)
    directory = session.directory if reuse else Path(
        tempfile.mkdtemp(prefix=args.backend+"-", dir=args.output)).resolve()
    if not args.no_build and not reuse:
        run_logged(["make", "-s", "--no-print-directory", "-C", HERE, args.backend,
                    f"EXTRA_FADD={int(args.extra_fadd)}", f"DIV_SLOTS={args.div_slots}"],
                   directory/"build.log", args.stream)
    if not args.stream:
        print(f"本次目录 {directory}", flush=True)
    if not reuse:
        (directory/"weights.f32").symlink_to(model/"weights.f32")
        shutil.copyfile(BUILD/"sm.bin", directory/"sm.bin")
        if args.schedule != "immediate":
            (directory/args.schedule).touch()
        if args.cache_ffn:
            (directory/"cache_ffn").touch()
        if session:
            (directory/"resident").touch()
            session.directory = directory
    request_words = [preset, steps, "@"+args.attention, "+"+args.ops]
    if args.norm != "strict":
        request_words.append("/"+args.norm)
    request_words.extend(ids)
    (directory/"sm-request.txt").write_text(" ".join(map(str, request_words))+"\n")
    if args.display != "off":
        label = prompt if prompt is not None else " ".join(map(str, ids))
        write_display(directory, args.display, tokenizer, label if args.screen else None, reuse=reuse)
    sampling = dict(temperature=args.temperature, top_p=args.top_p, seed=args.seed,
                    no_repeat_ngram=args.no_repeat_ngram)
    if args.temperature or args.no_repeat_ngram:
        (directory/"sampling.txt").write_text(" ".join(map(str, sampling.values()))+"\n")
    if args.backend in ("sim", "tiny"):
        command = [TINY if args.backend == "tiny" else SIM, "record" if args.verify else "sim", directory]
    else:
        binary = RTL_ADD if args.extra_fadd else RTL
        if args.div_slots == 4:
            binary = binary.parent.with_name(binary.parent.name + "-div4") / binary.name
        command = [binary, "--tinygpt-sm", directory, "--max-cycles", "100000000",
                   "--perf-log", directory/"perf.log"]
        if not args.verify:
            command.append("--no-check")
    start = time.monotonic()
    with (directory/"run.log").open("w") as log:
        if session:
            streamed = stream_tokens(session.lines(command), log, tokenizer, ids, steps, 0, True)
        elif args.stream:
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True) as proc:
                try:
                    streamed = stream_tokens(proc.stdout, log, tokenizer, ids, steps,
                                             args.char_delay_ms, args.events)
                except BaseException:
                    proc.terminate()
                    raise
                if proc.wait():
                    raise ValueError(f"{args.backend} 推理失败，详见 {directory/'run.log'}")
        elif args.backend in ("rtl", "tiny"):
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
        run_logged([SIM, "check", directory], directory/"verify.log", args.stream)
    result = [int(v) for v in (directory/"device/ids.txt").read_text().split()]
    if len(result) != steps:
        raise ValueError("生成 ID 数量不符")
    if args.stream and streamed != result:
        raise ValueError(f"流式输出与设备 ID 不符，详见 {directory/'run.log'}")
    if args.display != "off":
        lines = (directory/"run.log").read_text().splitlines()
        frames = [m for line in lines if (m := FRAME.fullmatch(line))]
        if args.screen:
            check_screen(directory, lines)
        if [(int(m[1]), int(m[2])) for m in frames] != list(enumerate(result)):
            raise ValueError("2D 帧序列与生成 ID 不符")
    waits = int(re.search(r"Compute waits=(\d+)", (directory/"run.log").read_text())[1])
    data = dict(backend=args.backend, attention=args.attention, ops=args.ops, norm=args.norm,
                schedule=args.schedule, compute_waits=waits, reused=reuse,
                display=args.display, screen=args.screen,
                extra_fadd=args.extra_fadd, div_slots=1 if args.backend == "tiny" else args.div_slots,
                cache_ffn=args.cache_ffn, sampling=sampling,
                stream=args.stream, char_delay_ms=args.char_delay_ms if args.stream else 0,
                model=str(model), prompt=prompt, input_ids=ids,
                generated_ids=result, elapsed_seconds=elapsed, verified=args.verify)
    if timing:
        data["rtl"] = timing
    if tokenizer:
        data["continuation"] = tokenizer.decode(result, skip_special_tokens=False)
        data["text"] = tokenizer.decode(ids+result, skip_special_tokens=False)
        if not args.stream:
            print(data["text"])
    elif not args.stream:
        print("生成 ID", *result)
    (directory/"result.json").write_text(json.dumps(data, ensure_ascii=False, indent=2)+"\n")
    if args.events:
        emit("done", seconds=elapsed, rtl=timing, verified=args.verify, waits=waits, reused=reuse)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--prompt", help="输入文本，省略时从终端读取一行")
    source.add_argument("--prompt-file", type=Path, help="读取 UTF-8 文件，保留换行")
    source.add_argument("--fixture", action="store_true", help="使用模型目录中的固定输入 ID")
    parser.add_argument("--tokens", type=int, help="新 token 数，默认 16，debug 默认 2")
    parser.add_argument("--attention", choices=ATTENTION_MODES,
                        help="默认双 SM 分头，v1 单行从第 17 个位置起拆分历史")
    parser.add_argument("--norm", choices=NORM_MODES, default="strict",
                        help="单行 LayerNorm，strict 按列累加，tree 单 warp 树形，fast 四 warp 树形")
    parser.add_argument("--div-slots", type=int, choices=(2, 4), default=2,
                        help="RTL 每个 SM 的 FP32 除法槽数量，默认 2")
    parser.add_argument("--extra-fadd", action="store_true",
                        help="在 RTL 中为每个 SM 增加一条独立的 FP32 加减通路")
    parser.add_argument("--ops", choices=OP_MODES,
                        help="默认单行按列量化，fused 可回退按行量化")
    parser.add_argument("--temperature", type=float, default=0.0, help="温度，默认 0 为贪心解码")
    parser.add_argument("--top-p", type=float, default=1.0, help="按累计概率保留候选，需正温度")
    parser.add_argument("--seed", type=int, default=42, help="随机采样种子")
    parser.add_argument("--no-repeat-ngram", type=int, default=0,
                        help="禁止重复连续 N 个 token，含提示词，默认 0 关闭")
    parser.add_argument("--model", type=Path, default=BUILD/"run/prompt0")
    parser.add_argument("--backend", choices=("sim", "rtl", "tiny"), default="sim",
                        help="sim 指令模拟，rtl 双 SM 仿真，tiny 单 SM Zynq 仿真（默认 multi/multi/batch）")
    parser.add_argument("--verify", action="store_true", help="保存整数和中间状态，生成后与独立主机参考逐项核对")
    parser.add_argument("--stream", action="store_true", help="逐步显示生成文本，日志保留在运行目录。固定样例显示 ID")
    parser.add_argument("--screen", action="store_true", help="写入提示词并校验 480×270 完整显示帧")
    parser.add_argument("--display", choices=("off", "serial", "overlap"), default="off",
                        help="将新 token 送到 2D 帧缓冲，串行或与下一步嵌入重叠")
    parser.add_argument("--events", action="store_true", help="以 JSON Lines 输出文本、像素和计数")
    parser.add_argument("--schedule", choices=("immediate", "batch", "pipeline"),
                        help="逐算子同步、按层批量提交或流水融合（v1 columns，其余沿用批量提交）")
    parser.add_argument("--cache-ffn", action="store_true",
                        help="在 v1 columns 流水预填充达到 16 行时，由同一 SM 共享 FFN 通道参数")
    parser.add_argument("--resident", action="store_true",
                        help="常驻设备，从标准输入逐行读取 JSON 字符串提示词，仅保留最后一轮输出")
    parser.add_argument("--char-delay-ms", type=float, default=25,
                        help="流式显示时每个字符的间隔毫秒数，0 为立即显示，默认 25")
    parser.add_argument("--output", type=Path, default=BUILD/"inference", help="请求子目录的父目录")
    parser.add_argument("--no-build", action="store_true", help="使用已编译的镜像和后端")
    try:
        args = parser.parse_args()
        tiny = args.backend == "tiny"
        args.attention = args.attention or ("multi" if tiny else "history")
        args.ops = args.ops or ("multi" if tiny else "columns")
        args.schedule = args.schedule or ("batch" if tiny else "pipeline")
        if tiny and (args.attention not in ("serial", "reuse", "multi") or
                     args.ops not in ("single", "gelu", "multi") or
                     args.schedule == "pipeline" or args.cache_ffn):
            parser.error("tiny 仅支持单 SM 调度，请使用 --attention multi --ops multi --schedule batch")
        if not args.resident:
            run(args)
            return
        if args.prompt is not None or args.prompt_file or args.fixture:
            parser.error("--resident 从标准输入读取提示词")
        args.events = True
        tokenizer_for(args.model.resolve())  # Re-exec the venv before consuming stdin.
        session = Resident()
        try:
            for line in sys.stdin:
                args.prompt = json.loads(line)
                if not isinstance(args.prompt, str):
                    raise ValueError("提示词必须是 JSON 字符串")
                run(args, session)
        finally:
            session.close()
    except (OSError, ValueError, KeyError, EOFError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
