"""In-process Tk integration check; no Windows UI automation or device touches."""

import json
import time
import tkinter as tk

from controller_mapper.cli import DEFAULT_PROFILE
from controller_mapper.gui import MapperWindow
from controller_mapper.xinput import XInputReader


def main():
    root = tk.Tk()
    root.withdraw()
    app = MapperWindow(root, DEFAULT_PROFILE)
    root.update()
    profile = app._profile()
    assert profile.poll_hz == 60
    assert app.mode.get() == "模拟"
    assert app.calibrated.get() is False
    app._canvas_rect = (10, 10, 600, 400)
    app.target.set("buttons.a")

    class Click:
        x, y = 490, 310

    app.place_target(Click())
    assert app._profile().buttons["a"].x == .8
    assert app._profile().buttons["a"].y == .75
    app.mode.set("真实输出")
    app.start()
    assert not app.worker  # uncalibrated live output is rejected without connecting
    app.mode.set("模拟")

    controllers = XInputReader.discover()
    tested_controller = bool(controllers)
    if controllers:
        app.slot.set(str(controllers[0].index))
        app.start()
        deadline = time.monotonic() + 0.4
        while time.monotonic() < deadline:
            root.update()
            time.sleep(.01)
        app.stop()
        deadline = time.monotonic() + 2
        while app.worker.is_alive() and time.monotonic() < deadline:
            root.update()
            time.sleep(.01)
        assert not app.worker.is_alive(), "dry-run worker did not stop"
        root.update()
    root.destroy()
    print(json.dumps({"tk_smoke": "passed", "xinput_dry_run": tested_controller, "device_touches_sent": 0}))


if __name__ == "__main__":
    main()
