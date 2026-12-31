#!/usr/bin/env python3
"""Compile and run a trusted framebuffer kernel on the Navigator 7020."""
import argparse
import fcntl
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

from capture import capture
from uart_plan import Upload, checksum

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BUILD = ROOT/"fpga/build/navigator7020"
SIM = ROOT/"hw/tiny-rtl/build/tinygpt/tinygpt-zynq"
PIXELS = 320*240


def word(value):
    number = int(value, 0)
    if not -(1 << 31) <= number < 1 << 32:
        raise ValueError("参数超出 32 位范围")
    return number & 0xffffffff


def clear_color(base, frame, speed):
    result = base & 0xff000000
    for factor, shift in enumerate((16, 8, 0), 1):
        x = (((base >> shift) & 255) + frame * speed * factor) & 511
        result |= min(x, 511-x) << shift
    return result


def prepare(args, run):
    source = args.source.resolve(strict=True)
    image = run/"kernel.bin"
    if source.suffix == ".sg":
        subprocess.run([sys.executable, ROOT/"sw/compiler.py", source, "-o", run/"kernel.S",
                        "--image", image, "-q"], check=True)
    elif source.suffix.lower() == ".s":
        subprocess.run([sys.executable, ROOT/"sw/assembly.py", source,
                        "--format", "image", "--single-sm", "-o", image], check=True)
    elif source.suffix == ".bin":
        image.write_bytes(source.read_bytes())
    else:
        raise ValueError("请指定 .sg、.S 或 SGK1 .bin 文件")
    if args.params is None:
        if source.stem != "clear":
            raise ValueError("自定义程序请用 --params 按内核签名传入常量字")
        params = [PIXELS, args.color, 8*args.warps, 0, args.speed]
        index = 3
    else:
        params = args.params
        index = args.frame_word
    if index is not None and not 0 <= index < len(params):
        raise ValueError("--frame-word 为从零开始的参数下标")
    plan = run/"plan.bin"
    subprocess.run([BUILD/"kernel-pack", image, plan, str(args.frames or 0), str(args.warps),
                    "none" if index is None else str(index), str(int(args.dump and args.frames is not None)),
                    *map(str, params)], check=True)
    return plan


def board(args, run, plan, on_line=None):
    port = args.port.resolve()
    info = Path("/sys/class/tty")/port.name/"device/../uevent"
    if not info.is_file() or "product=1a86/7523/" not in info.read_text().lower():
        raise ValueError(f"未找到 CH340 串口 {port}，请参阅 ps/README.md 的串口排障")
    mode = "hdmi" if args.hdmi else "kernel"

    def start():
        if args.reuse:
            if os.write(serial.fileno(), b"NEXT") != 4:
                raise OSError("无法发送 NEXT")
            return
        print("正在通过 JTAG 加载", mode, flush=True)
        with (run/"boot.log").open("wb") as log:
            subprocess.run(["xsdb", HERE.parent/"boot.tcl", args.cable, plan, run/"board", mode],
                           cwd=BUILD, stdin=subprocess.DEVNULL, stdout=log,
                           stderr=subprocess.STDOUT, check=True, timeout=180,
                           start_new_session=on_line is not None)

    uart = run/"board.uart"
    with port.open("r+b", buffering=0) as serial, uart.open("wb") as output, \
            (run/"board.uart.raw").open("wb") as raw:
        fcntl.flock(serial, fcntl.LOCK_EX | fcntl.LOCK_NB)
        capture(serial.fileno(), output, 360 + (args.frames or 0)*2, raw,
                Upload(plan.read_bytes(), resident=True, kernel=True, stream=on_line is not None),
                start=start, echo=not args.dump, ready_timeout=8, on_line=on_line)
    if on_line:
        return
    lines = uart.read_text("ascii").splitlines()
    if not lines or lines[0] != "TINYGPU START":
        raise ValueError("未收到 ARM 启动标记")
    return lines[1:]


class FrameResults:
    def __init__(self, args, run):
        self.args = args
        self.run = run
        self.frames = 0
        self.limit = args.frames
        self.pixels = []
        self.done = False

    def accept(self, line):
        args = self.args
        if self.done:
            raise ValueError("重复的执行结果")
        if line.startswith("RESULT "):
            if line != "RESULT 00000000" or not self.frames or self.frames != self.limit:
                raise ValueError(f"执行异常 {line}，已收到 {self.frames}/{self.limit} 帧")
            self.done = True
            return
        kind, *values = line.split()
        if any(len(x) != 8 or not all(c in "0123456789abcdef" for c in x) for x in values):
            raise ValueError(f"记录格式错误 {line}")
        last_dump = args.dump and self.frames+1 == self.limit
        if kind == "SPAN" and last_dump:
            length, value = (int(x, 16) for x in values)
            if not 1 <= length <= PIXELS-len(self.pixels):
                raise ValueError(f"像素行程长度异常 {line}")
            self.pixels.extend([value]*length)
            return
        if kind != "FRAME" or (self.limit is not None and self.frames >= self.limit):
            raise ValueError(f"意外的帧记录 {line}")
        step, first, different, digest = (int(x, 16) for x in values)
        if step != (self.frames & 0xffffffff) or different >= PIXELS:
            raise ValueError(f"帧号或像素统计异常 {line}")
        if args.params is None:
            expected = clear_color(args.color, step, args.speed)
            if different or first != expected or checksum([expected]*PIXELS) != digest:
                raise ValueError(f"第 {step} 帧清屏校验失败，预期 {expected:08x}，收到 {line}")
        if last_dump and (len(self.pixels) != PIXELS or checksum(self.pixels) != digest):
            raise ValueError("串口回读像素不完整或校验值不匹配")
        self.frames += 1

    def finish(self):
        if not self.done:
            raise ValueError("缺少执行结果")
        if self.args.dump:
            path = self.run/"frame.ppm"
            path.write_bytes(b"P6\n320 240\n255\n" +
                             b"".join((v & 0xffffff).to_bytes(3, "big") for v in self.pixels))
            print("已回读完整帧", path)
        print(f"PASS clear {self.frames} x {PIXELS} pixels" if self.args.params is None
              else f"完成 {self.frames} 帧，自定义程序需自行核对图案")


def check(args, run, lines):
    results = FrameResults(args, run)
    for line in lines:
        results.accept(line)
    results.finish()


def stream(args, run, plan):
    results = FrameResults(args, run)
    stopping = False
    mismatch = None
    sim = None

    def stop(signum, frame):
        nonlocal stopping
        if stopping:
            raise InterruptedError("已强制中断，请用 --hdmi 重新加载板卡会话")
        stopping = True

    def on_line(line):
        nonlocal mismatch
        if mismatch is not None:
            raise mismatch
        if line == b"TINYGPU START":
            return
        try:
            if sim and not args.rtl:
                reference = sim.stdout.readline().rstrip(b"\r\n")
                if reference != line:
                    raise ValueError(f"板卡与 RTL 不一致，收到 {line!r}，预期 {reference!r}")
            results.accept(line.decode("ascii"))
        except ValueError as exc:
            # Leave the resident ARM ready for NEXT on a frame mismatch.
            if line.startswith(b"FRAME ") and results.limit is None and not args.rtl:
                mismatch = exc
                return b"S"
            raise
        if not line.startswith(b"FRAME ") or results.limit is not None:
            return
        command = b"C"
        if stopping:
            # D requests one final launch with a run-length encoded dump.
            results.limit = results.frames + int(args.dump)
            command = b"D" if args.dump else b"S"
            print("正在回读末帧" if args.dump else "正在停止", flush=True)
        if sim:
            sim.stdin.write(command)
            sim.stdin.flush()
        return command

    previous = signal.signal(signal.SIGINT, stop)
    try:
        print("连续运行，按 Ctrl+C 在帧边界停止", flush=True)
        if args.rtl or args.verify:
            sim = subprocess.Popen([SIM, "plan", plan], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, start_new_session=True)
        if args.rtl:
            with (run/"rtl.log").open("wb") as log:
                for raw in sim.stdout:
                    log.write(raw)
                    line = raw.rstrip(b"\r\n")
                    if line.startswith(b"FRAME "):
                        print(line.decode("ascii"), flush=True)
                    on_line(line)
        else:
            board(args, run, plan, on_line)
        if sim and sim.wait(timeout=5):
            raise ValueError("RTL 执行失败")
        results.finish()
        if args.verify and not args.rtl:
            print("PASS RTL 帧统计与校验值一致")
    finally:
        signal.signal(signal.SIGINT, previous)
        if sim:
            if sim.poll() is None:
                sim.kill()
            sim.wait()
            sim.stdin.close()
            sim.stdout.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    target = p.add_mutually_exclusive_group()
    target.add_argument("--rtl", action="store_true", help="只运行 Verilator，不访问板卡")
    target.add_argument("--hdmi", action="store_true", help="加载独立的 HDMI 版比特流")
    target.add_argument("--reuse", action="store_true", help="复用上一次的内核会话，不复位或重新下载")
    p.add_argument("--verify", action="store_true", help="与同一计划的 RTL 逐帧统计对比")
    p.add_argument("--cable", default="C305B665ABCD")
    p.add_argument("--port", type=Path, default=Path("/dev/ttyUSB0"))
    p.add_argument("--warps", type=int, choices=range(1, 5), default=4)
    p.add_argument("--frames", "--frame", type=int, help="运行 1 到 4096 帧，省略时持续运行至 Ctrl+C")
    p.add_argument("--color", type=word, default=0xff00ff00)
    p.add_argument("--speed", type=word, default=6)
    p.add_argument("--params", "--param", type=word, nargs="*", help="按内核签名顺序传入 32 位常量字")
    p.add_argument("--frame-word", type=int, help="每帧加 1 的参数字下标，从 0 开始。例如 ripple 的 frame 是 3")
    p.add_argument("--dump", action="store_true", help="将末帧用游程编码回读到 frame.ppm")
    args = p.parse_args()
    if args.frames is not None and not 1 <= args.frames <= 4096:
        p.error("--frames 范围为 1 到 4096")
    if args.frame_word is not None and args.params is None:
        p.error("--frame-word 需要 --params")
    run = Path(tempfile.mkdtemp(prefix="kernel-", dir=BUILD))
    print("本轮目录", run, flush=True)
    plan = prepare(args, run)
    if args.frames is None:
        return stream(args, run, plan)
    if args.rtl or args.verify:
        with (run/"rtl.log").open("wb") as log:
            subprocess.run([SIM, "plan", plan], stdout=log, check=True)
        reference = (run/"rtl.log").read_text().splitlines()
    lines = reference if args.rtl else board(args, run, plan)
    check(args, run, lines)
    if args.verify and not args.rtl:
        if lines != reference:
            raise ValueError("板卡帧记录与 RTL 不一致")
        print("PASS RTL 帧统计与校验值一致")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, EOFError, subprocess.SubprocessError) as exc:
        sys.exit(f"运行失败，请检查本轮目录的日志。{exc}")
