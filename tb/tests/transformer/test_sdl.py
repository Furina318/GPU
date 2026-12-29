"""SDL dummy renderer, input editing, cancellation and full device readback."""
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT/"sw/ai"))
from display import HEIGHT, WIDTH, ROWS, monitor
from sdl import Editor, Window, infer_once


def check(model):
    assert set(map(chr, range(32,127))) <= ROWS.keys()
    editor = Editor("")
    for event in ("+Oce", "home", "right", "+n", "end", "+!", "back"):
        assert editor.edit(event)
    assert editor.text == "Once" and editor.cursor == 4
    assert editor.edit("clear") and not editor.text
    assert editor.edit("+Once upon a time")

    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)/"screen.argb"
        args = SimpleNamespace(model=model, tokens=4, backend="sim", display="overlap",
                               schedule="pipeline", ops="columns", norm="strict", div_slots=2, extra_fadd=False, cache_ffn=True,
                               verify=True, greedy=True, check_pixels=True, save_frame=dest)
        window = Window(1, False)
        try:
            for event in ("escape", "quit"):
                window.event = lambda busy: event
                state, _ = infer_once(window, args, editor.text)
                assert state == event and not dest.exists()
            del window.event
            base, y = monitor(editor.text)
            for mode in ("serial", "overlap"):
                args.display = mode
                state, pixels = infer_once(window, args, editor.text)
                assert state == "done" and len(pixels) == WIDTH*HEIGHT
                assert pixels[:y*WIDTH] == base[:y*WIDTH] and pixels != base
                assert dest.read_bytes() == pixels.tobytes()
                if mode == "serial":
                    previous = pixels
                else:
                    assert pixels == previous
            # Same process, shorter input, then the original input. --verify
            # checks the entire KV allocation, including rows beyond length.
            proc = window.proc
            state, short = infer_once(window, args, "Hi")
            assert state == "done" and short != previous
            state, again = infer_once(window, args, editor.text)
            assert state == "done" and again == previous and window.proc is proc
            log = next(Path(window.tmp.name).glob("*/run.log")).read_text()
            assert "Reused SM image" in log and "cached_ffn=1" in log
        finally:
            window.close()
    print("PASS editor, stop, close, repeat, serial and async SDL readback")


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())
