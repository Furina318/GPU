"""Capture one fresh TinyGPU run on a Linux USB serial port, 115200 8N1."""
import argparse
import os
from pathlib import Path
import select
import termios
import time
import tty


def capture(fd, output, timeout, raw, payload=None, *, start=None, echo=True, ready_timeout=None,
            on_line=None):
    previous = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        attrs = termios.tcgetattr(fd)
        attrs[2] = termios.CS8 | termios.CLOCAL | termios.CREAD
        attrs[4] = attrs[5] = termios.B115200
        termios.tcsetattr(fd, termios.TCSAFLUSH, attrs)
        if start:
            start()  # Arm the tty before the board can send READY.
        deadline = time.monotonic() + timeout
        ready_by = time.monotonic() + ready_timeout if ready_timeout else deadline
        buf = b""
        started = False
        if echo:
            print("Waiting for UART READY" if payload else "Waiting for TINYGPU START", flush=True)
        while True:
            waiting = payload and not payload.ready
            left = (ready_by if waiting else deadline) - time.monotonic()
            if left <= 0 or not select.select([fd], [], [], left)[0]:
                raise TimeoutError("UART READY timeout" if waiting else "UART timeout")
            chunk = os.read(fd, 4096)
            if not chunk:
                raise EOFError("USB serial disconnected")
            raw.write(chunk)
            raw.flush()
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.rstrip(b"\r")
                if not started:
                    reply = payload.reply(line) if payload else None
                    if reply:
                        pos = 0
                        while pos < len(reply):
                            pos += os.write(fd, reply[pos:pos+4096])
                        continue
                    if line.endswith(b"UPLOAD ERROR"):
                        raise ValueError("ARM rejected the uploaded plan")
                    if not line.endswith(b"TINYGPU START"):
                        continue
                    if payload and not payload.done:
                        raise ValueError("missing UART upload handshake")
                    started = True
                    line = b"TINYGPU START"
                output.write(line + b"\n")
                output.flush()
                if echo:
                    print(line.decode("ascii"), flush=True)
                if on_line:
                    reply = on_line(line)
                    if reply:
                        if os.write(fd, reply) != len(reply):
                            raise OSError("无法发送帧控制命令")
                        deadline = time.monotonic() + timeout
                if line.startswith(b"RESULT "):
                    return
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, previous)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port")
    parser.add_argument("log", type=Path)
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--plan", type=Path, help="upload a local plan when the ARM signals READY")
    args = parser.parse_args()
    payload = None
    if args.plan:
        from uart_plan import Upload
        payload = Upload(args.plan.read_bytes())
    with open(args.port, "r+b", buffering=0) as serial, args.log.open("wb") as output, \
            Path(str(args.log) + ".raw").open("wb") as raw:
        capture(serial.fileno(), output, args.timeout, raw, payload)
