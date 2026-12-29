#!/usr/bin/env python3
"""Interactive SDL2 monitor. Keep the device process and its logs off the UI thread."""
import argparse
import ctypes as ct
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

from display import COLS, HEIGHT, WIDTH, clear_output, draw_columns, monitor

HERE = Path(__file__).resolve().parent


class Window:
    def __init__(self, scale, fullscreen):
        self.proc = self.tmp = self.command = None
        lib = self.lib = ct.CDLL(str(HERE/"build/sdl_window.so"))
        lib.monitor_open.argtypes = [ct.c_int]*4
        lib.monitor_event.argtypes = [ct.c_int]
        lib.monitor_event.restype = ct.c_char_p
        lib.monitor_update.argtypes = [ct.c_void_p] + [ct.c_int]*4
        lib.monitor_check.argtypes = [ct.c_void_p]
        lib.monitor_close.restype = None
        if lib.monitor_open(WIDTH, HEIGHT, scale, fullscreen):
            lib.monitor_close()
            raise RuntimeError("无法打开 SDL2 窗口")

    def draw(self, pixels, x=0, y=0, width=WIDTH, height=HEIGHT):
        if len(pixels) != WIDTH*HEIGHT or self.lib.monitor_update(
                pixels.buffer_info()[0], x, y, width, height):
            raise RuntimeError("SDL2 画面更新失败")

    def event(self, busy):
        return self.lib.monitor_event(15 if busy else 200).decode("utf-8", "replace")

    def request(self, args, prompt):
        cmd = [sys.executable, HERE/"infer.py", "--no-build", "--events", "--screen",
               "--display", args.display, "--resident",
               "--backend", args.backend, "--model", args.model, "--tokens", str(args.tokens),
               "--schedule", args.schedule, "--ops", args.ops, "--norm", args.norm, "--div-slots", str(args.div_slots)]
        if args.cache_ffn:
            cmd.append("--cache-ffn")
        if args.extra_fadd:
            cmd.append("--extra-fadd")
        if args.verify:
            cmd.append("--verify")
        if not args.greedy:
            cmd.extend(["--temperature", "0.55", "--top-p", "0.9", "--no-repeat-ngram", "4"])
        if self.command != cmd or self.proc.poll() is not None:
            self.stop()
            self.tmp = tempfile.TemporaryDirectory(prefix="minigpu-sdl-")
            self.proc = subprocess.Popen([*cmd, "--output", self.tmp.name], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, start_new_session=True)
            self.command = cmd
            os.set_blocking(self.proc.stdout.fileno(), False)
        self.proc.stdin.write((json.dumps(prompt)+"\n").encode())
        self.proc.stdin.flush()
        return self.proc, Path(self.tmp.name)

    def stop(self):
        if self.proc:
            finish_child(self.proc)
            self.proc = self.command = None
        if self.tmp:
            self.tmp.cleanup()
            self.tmp = None

    def close(self):
        self.stop()
        self.lib.monitor_close()


class Editor:
    def __init__(self, text):
        self.text = text
        self.cursor = len(text)

    def edit(self, event):
        i = self.cursor
        if event.startswith("+"):
            fragment = event[1:].replace("\n", " ").replace("\t", " ")
            if not fragment.isascii() or not fragment.isprintable():
                print("当前字库仅支持可打印英文字符。", file=sys.stderr)
                return False
            if len(self.text)+len(fragment) >= COLS*12:
                print("输入超出画面范围。", file=sys.stderr)
                return False
            self.text = self.text[:i] + fragment + self.text[i:]
            self.cursor += len(fragment)
        elif event == "clear":
            self.text, self.cursor = "", 0
        elif event == "back" and i:
            self.text, self.cursor = self.text[:i-1]+self.text[i:], i-1
        elif event == "del":
            self.text = self.text[:i]+self.text[i+1:]
        elif event in ("left", "right", "home", "end"):
            self.cursor = {"left": max(0, i-1), "right": min(len(self.text), i+1),
                           "home": 0, "end": len(self.text)}[event]
        else:
            return False
        return True


def finish_child(proc):
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.wait()
    proc.stdin.close()
    proc.stdout.close()


def infer_once(window, args, prompt):
    """Service SDL while the child produces newline-delimited device events."""
    pixels, _ = monitor(prompt)
    window.draw(pixels)
    complete = False
    try:
        proc, tmp = window.request(args, prompt)
        print(f"\n{args.backend}  {args.norm}  {args.display}  {args.tokens} tokens", flush=True)
        pending = b""
        result = None
        frames = 0
        while result is None:
            action = window.event(True)
            if action in ("quit", "escape"):
                print("推理已取消")
                return action, pixels
            if action == "draw":
                window.draw(pixels)
            try:
                chunk = os.read(proc.stdout.fileno(), 16384)
            except BlockingIOError:
                continue
            if not chunk:
                break
            lines = (pending + chunk).split(b"\n")
            pending = lines.pop()
            for line in lines:
                e = json.loads(line)
                if e["event"] == "start":
                    print(f"输入 {e['inputs']} tokens，正在预填充…", flush=True)
                elif e["event"] == "token":
                    cost = f"  {e['cycles']:,} cycles" if e["cycles"] else ""
                    print(f"{e['index']+1:3}  ID={e['token']:4}  GEMM={e['gemm']:4}  "
                          f"SM={e['sm']:4}{cost}", flush=True)
                elif e["event"] == "clear":
                    clear_output(pixels, e["y"])
                    window.draw(pixels)
                elif e["event"] == "frame":
                    x, y, masks = e["x"], e["y"], bytes.fromhex(e["bits"])
                    draw_columns(pixels, x, y, masks)
                    window.draw(pixels, x, y, len(masks), 8)
                    frames += 1
                elif e["event"] == "done":
                    result = e
        if not result or frames != args.tokens:
            for log in Path(tmp).glob("*/run.log"):
                print(log.read_text()[-500:], file=sys.stderr)
            raise RuntimeError("推理未完成，请检查终端提示")
        raw = next(Path(tmp).glob("*/device/screen.argb")).read_bytes()
        if raw != pixels.tobytes():
            raise RuntimeError("SDL 像素与设备帧不一致")
        if args.check_pixels and window.lib.monitor_check(pixels.buffer_info()[0]):
            raise RuntimeError("SDL 渲染器回读与设备帧不一致")
        if args.save_frame:
            args.save_frame.write_bytes(raw)
        state = "复用模型" if result["reused"] else "首次装载"
        print(f"{state}  {result['seconds']:.3f} s  {result['waits']} 次计算同步  "
              f"{frames} 次局部更新  整帧一致", flush=True)
        if result["rtl"]:
            r = result["rtl"]
            print(f"RTL 总周期 {r['total_cycles']:,}  预填充 {r['prefill_cycles']:,}  "
                  f"SM 与 2D 重叠 {r['display']['overlap_cycles']:,} 周期", flush=True)
        complete = True
        return "done", pixels
    finally:
        if not complete:
            window.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--backend", choices=("sim", "rtl"), default="sim")
    parser.add_argument("--tokens", type=int, default=32)
    parser.add_argument("--display", choices=("serial", "overlap"), default="overlap")
    parser.add_argument("--schedule", choices=("immediate", "batch", "pipeline"), default="pipeline")
    parser.add_argument("--ops", default="columns")
    parser.add_argument("--norm", default="strict")
    parser.add_argument("--div-slots", type=int, default=2)
    parser.add_argument("--cache-ffn", action="store_true")
    parser.add_argument("--extra-fadd", action="store_true")
    parser.add_argument("--greedy", action="store_true")
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--scale", type=int, choices=range(1, 5), default=2)
    parser.add_argument("--fullscreen", action="store_true")
    parser.add_argument("--prompt", default="Once upon a time, a little rabbit")
    parser.add_argument("--autostart", action="store_true", help="启动后先演示一次，保留交互窗口")
    parser.add_argument("--once", action="store_true", help="自动提交并在完成后退出")
    parser.add_argument("--save-frame", type=Path, help="导出最后一帧的原始 ARGB8888 像素")
    parser.add_argument("--check-pixels", action="store_true", help="在 1:1 窗口下核对 SDL 渲染结果")
    args = parser.parse_args()
    if not args.prompt.isascii() or not args.prompt.isprintable() or len(args.prompt) >= COLS*12:
        parser.error("提示词需要使用可打印英文字符，长度须在屏幕范围内")
    if args.check_pixels and (args.scale != 1 or args.fullscreen):
        parser.error("--check-pixels 需要 --scale 1 且关闭全屏")
    if not (args.model/"tokenizer.json").is_file():
        parser.error(f"{args.model} 缺少文本模型，请指定 MODEL=目录")
    editor = Editor(args.prompt)
    window = Window(args.scale, args.fullscreen)
    print(f"miniGPU · {args.model} · 输入英文  Enter 运行  Ctrl+U 清空  Ctrl+V 粘贴  "
          "F11 全屏  Esc 取消或退出", flush=True)
    try:
        pixels, _ = monitor(editor.text, editor.cursor)
        window.draw(pixels)
        submit = args.autostart or args.once
        while True:
            action = "run" if submit else window.event(False)
            submit = False
            if action in ("quit", "escape"):
                return
            if action == "draw":
                window.draw(pixels)
            elif action == "run" and editor.text.strip():
                try:
                    state, pixels = infer_once(window, args, editor.text)
                    if state == "quit" or args.once:
                        return
                    if state == "done":
                        continue
                except (OSError, ValueError, RuntimeError) as exc:
                    if args.once:
                        raise
                    print(exc, file=sys.stderr)
                pixels, _ = monitor(editor.text, editor.cursor)
                window.draw(pixels)
            elif editor.edit(action):
                pixels, _ = monitor(editor.text, editor.cursor)
                window.draw(pixels)
            elif args.once:
                parser.error("提示词不能为空")
    finally:
        window.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError, ValueError) as exc:
        sys.exit(str(exc))
