#!/usr/bin/env python3
"""领航者 7020 上的 TinyGPT 多轮续写。首次输入后才复位板卡。"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from capture import capture
from uart_plan import Upload

HERE = Path(__file__).resolve().parent
BUILD = HERE.parents[1] / "build/navigator7020"
sys.path.insert(0, str(HERE.parents[2] / "sw/ai"))
import infer

HELP = "/new 清空上下文  /continue 继续生成  /tokens N 设置长度  /quit 退出"


def context_ids(history, new, steps, limit):
    room = limit + 1 - steps
    if len(new) > room:
        raise ValueError(f"新输入有 {len(new)} 个 token，最多 {room} 个，请缩短输入或降低 /tokens")
    if not new and not history:
        raise ValueError("请先输入一段文本")
    return (history + new)[-room:]


def parse_tokens(lines, steps):
    if not lines or lines[0] != "TINYGPU START":
        raise ValueError("缺少 ARM 启动标记")
    if lines[-1] == "RESULT 00000007":
        raise ValueError("ARM 拦截了未对齐或越界的写地址，检查串口日志 " + " ".join(lines[-2:]))
    if lines[-1] != "RESULT 00000000":
        raise ValueError("ARM 推理未完成 " + " ".join(lines[-2:]))
    ids = []
    for line in lines[1:-1]:
        if not re.fullmatch(r"TOKEN [0-9a-f]{8} [0-9a-f]{8} [0-9a-f]{8}", line):
            raise ValueError(f"串口记录异常 {line!r}")
        _, index, token, _ = line.split()
        if int(index, 16) != len(ids) or int(token, 16) >= 1024:
            raise ValueError(f"token 序号或 ID 异常 {line}")
        ids.append(int(token, 16))
    if len(ids) != steps:
        raise ValueError(f"预期 {steps} 个 token，实际收到 {len(ids)} 个")
    return ids


def pack(directory, model, preset, ids, steps):
    directory.mkdir()
    (directory/"weights.f32").symlink_to(model/"weights.f32")
    shutil.copyfile(infer.BUILD/"sm.bin", directory/"sm.bin")
    (directory/"batch").touch()
    request = [preset, steps, "@multi", "+multi", *ids]
    (directory/"sm-request.txt").write_text(" ".join(map(str, request)) + "\n")
    plan = directory/"plan.bin"
    subprocess.run([BUILD/"pack", directory, plan], check=True)
    return plan


def generate(serial, cable, directory, plan, first, steps, verify):
    fd = serial.fileno()
    def start():
        if not first:
            if os.write(fd, b"NEXT") != 4:
                raise OSError("串口 NEXT 发送失败")
            return
        print("正在加载板卡，第一次传输模型可能需要几分钟。", flush=True)
        with (directory/"boot.log").open("wb") as log:
            subprocess.run(["xsdb", HERE.parent/"boot.tcl", cable, plan, directory/"board", "chat"],
                           cwd=BUILD, stdin=subprocess.DEVNULL, stdout=log,
                           stderr=subprocess.STDOUT, check=True, timeout=180)

    payload = Upload(plan.read_bytes(), resident=True, verbose=first)
    uart = directory/"board.uart"
    with uart.open("wb") as output, (directory/"board.uart.raw").open("wb") as raw:
        capture(fd, output, 420, raw, payload, start=start, echo=False)
    lines = uart.read_text("ascii").splitlines()
    result = parse_tokens(lines, steps)
    if verify:
        print("正在用相同计划进行 RTL 复核…", flush=True)
        rtl = directory/"rtl.log"
        with rtl.open("wb") as log:
            subprocess.run([infer.TINY, "plan", plan], stdout=log, check=True)
        if lines[1:] != rtl.read_text().splitlines():
            raise ValueError("板卡与 RTL 的 token 或 logits 校验值不一致")
        print("PASS 板卡与 RTL 的 token 和 logits 校验值一致")
    return result, payload.sent


def chat(args):
    model = args.model.resolve()
    meta, preset = infer.load_model(model)
    tokenizer = infer.tokenizer_for(model)
    limit = meta["context"]
    steps = args.tokens
    if not 1 <= steps <= limit:
        raise ValueError(f"生成长度范围为 1 到 {limit}")
    port = args.port.resolve()
    info = Path("/sys/class/tty")/port.name/"device/../uevent"
    if not info.is_file() or "product=1a86/7523/" not in info.read_text().lower():
        raise ValueError(f"未找到 CH340 串口 {port}")
    if not shutil.which("xsdb"):
        raise ValueError("请先 source ~/Xilinx/Vivado/2024.1/settings64.sh")
    required = [BUILD/"pack", BUILD/"tiny_uart.elf", BUILD/"tiny_gpu.bit", infer.BUILD/"sm.bin"]
    if args.verify:
        required.append(infer.TINY)
    for path in required:
        if not path.is_file():
            raise ValueError(f"缺少 {path}")
    session = Path(tempfile.mkdtemp(prefix="chat-", dir=BUILD))
    print(f"会话目录 {session}\nTinyGPT 英文故事续写，上下文 {limit}，本轮生成 {steps} 个 token。")
    print(HELP, flush=True)
    history = []
    turn = 0
    with port.open("r+b", buffering=0) as serial:
        fcntl.flock(serial, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            try:
                text = args.prompt if args.prompt is not None else input("/> ")
            except EOFError:
                break
            command = text.strip()
            if args.prompt is None:
                if command in ("/quit", "/exit"):
                    break
                if command == "/new":
                    history.clear()
                    print("上下文已清空")
                    continue
                if command.startswith("/tokens"):
                    parts = command.split()
                    if len(parts) == 2 and parts[1].isdecimal() and 1 <= int(parts[1]) <= limit:
                        steps = int(parts[1])
                        print(f"每轮生成 {steps} 个 token")
                    else:
                        print(f"用法 /tokens 1–{limit}")
                    continue
                if command.startswith("/") and command != "/continue":
                    print(HELP)
                    continue
                if not command:
                    continue
            elif not command:
                raise ValueError("提示词不能为空")
            more = args.prompt is None and command == "/continue"
            new = [] if more else tokenizer.encode(text, add_special_tokens=False).ids
            if history and new:
                separator = tokenizer.encode("\n", add_special_tokens=False).ids
                if len(separator) + len(new) + steps - 1 <= limit:
                    new = separator + new
            try:
                ids = context_ids(history, new, steps, limit)
            except ValueError as e:
                if args.prompt is not None:
                    raise
                print(e)
                continue
            dropped = len(history) + len(new) - len(ids)
            if dropped:
                print(f"上下文已满，移除最早的 {dropped} 个 token")
            directory = session/f"{turn+1:04d}"
            begin = time.monotonic()
            print(f"正在推理，输入 {len(ids)} 个 token…", flush=True)
            plan = pack(directory, model, preset, ids, steps)
            try:
                result, sent = generate(serial, args.cable, directory, plan, turn == 0, steps, args.verify)
            except (ValueError, OSError, EOFError, subprocess.SubprocessError) as e:
                raise ValueError(f"{e}，本轮日志在 {directory}") from e
            continuation = tokenizer.decode(result, skip_special_tokens=False)
            history = ids + result
            turn += 1
            elapsed = time.monotonic() - begin
            record = dict(model=str(model), prompt=text, input_ids=ids, generated_ids=result,
                          continuation=continuation, sent_blocks=sent, elapsed_seconds=elapsed,
                          rtl_checked=args.verify)
            (directory/"turn.json").write_text(json.dumps(record, ensure_ascii=False, indent=2)+"\n")
            print(f"TinyGPT > {continuation}\n[{elapsed:.1f} 秒，传输 {sent} 块]", flush=True)
            if args.prompt is not None:
                break


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cable", help="JTAG 下载器序列号")
    parser.add_argument("port", type=Path, help="CH340 串口")
    parser.add_argument("--model", type=Path, default=infer.BUILD/"run128/prompt0")
    parser.add_argument("--tokens", type=int, default=16)
    parser.add_argument("--prompt", help="只执行一次指定输入，默认交互")
    parser.add_argument("--verify", action="store_true", help="逐轮在 Verilator 复核 ID 和 logits 校验值")
    try:
        chat(parser.parse_args())
    except KeyboardInterrupt:
        print("\n已停止")
        sys.exit(130)
    except (ValueError, OSError, EOFError, subprocess.SubprocessError) as e:
        sys.exit(f"推理中止。{e}")
