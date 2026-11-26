"""Small local desktop panel with an offline coordinate editor."""

from __future__ import annotations

import asyncio
import json
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .backends import DryRunBackend, open_coredevice
from .cli import doctor
from .model import Profile
from .runtime import RuntimeStatus, run_mapping
from .xinput import XInputReader, emergency_pressed

BG = "#101922"
PANEL = "#172430"
INK = "#e4ecf1"
MUTED = "#9caebb"
ACCENT = "#69dbb7"


class MapperWindow:
    def __init__(self, root: tk.Tk, profile_path: Path):
        self.root = root
        self.path = profile_path
        self.events: queue.SimpleQueue = queue.SimpleQueue()
        self.latest: RuntimeStatus | None = None
        self.worker: threading.Thread | None = None
        self.stop_event = threading.Event()
        self._closing = False
        self._preview_image = None
        self._source_image = None
        self._canvas_rect = (0, 0, 1, 1)
        self.udid = tk.StringVar()
        self.slot = tk.StringVar(value="0")
        self.mode = tk.StringVar(value="模拟")
        self.calibrated = tk.BooleanVar(value=False)
        self.target = tk.StringVar(value="left_stick.center")
        self.status = tk.StringVar(value="先检测设备，在模拟模式检查手柄，再校准坐标。")
        self.stats = tk.StringVar(value="未开始 · 最多五个同时触点")
        self._build()
        self._load(profile_path)
        self.root.after(100, self._poll)
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.bind("<F8>", lambda event: self.stop())

    def _build(self):
        self.root.title("iPad Controller Mapper · 个人验证版 0.1")
        self.root.geometry("1160x820")
        self.root.minsize(960, 700)
        self.root.configure(bg=BG)
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=INK, font=("Microsoft YaHei UI", 10))
        style.configure("Muted.TLabel", foreground=MUTED)
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 23, "bold"))
        style.configure("TButton", padding=(12, 7), font=("Microsoft YaHei UI", 10))
        style.configure("TCheckbutton", background=BG, foreground=INK, font=("Microsoft YaHei UI", 10))
        style.map("TCheckbutton", background=[("active", PANEL)])
        style.configure("TCombobox", padding=4)
        outer = ttk.Frame(self.root, padding=22)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="把手柄输入，送到 iPad。", style="Title.TLabel").pack(anchor="w")
        ttk.Label(outer, text="Windows 辅助原型  /  mini 6 · iPadOS 27  /  五指触摸已验证 · 游戏按当前布局校准", style="Muted.TLabel").pack(anchor="w", pady=(6, 16))
        toolbar = ttk.Frame(outer)
        toolbar.pack(fill="x")
        self.detect_button = ttk.Button(toolbar, text="检测设备", command=self.detect)
        self.detect_button.pack(side="left")
        ttk.Label(toolbar, text="  iPad UDID ").pack(side="left")
        self.device_picker = ttk.Combobox(toolbar, textvariable=self.udid, width=34)
        self.device_picker.pack(side="left", fill="x", expand=True)
        ttk.Label(toolbar, text="  手柄槽位 ").pack(side="left")
        ttk.Combobox(toolbar, textvariable=self.slot, values=["0", "1", "2", "3"], width=3, state="readonly").pack(side="left")
        runbar = ttk.Frame(outer)
        runbar.pack(fill="x", pady=(12, 16))
        self.mode_picker = ttk.Combobox(runbar, textvariable=self.mode, values=["模拟", "真实输出"], width=10, state="readonly")
        self.mode_picker.pack(side="left")
        self.calibration_check = ttk.Checkbutton(runbar, text="已校准当前配置与横屏方向", variable=self.calibrated)
        self.calibration_check.pack(side="left", padx=12)
        self.start_button = ttk.Button(runbar, text="开始", command=self.start)
        self.start_button.pack(side="right")
        ttk.Button(runbar, text="停止  F8", command=self.stop).pack(side="right", padx=8)
        ttk.Label(outer, textvariable=self.status, wraplength=1090).pack(anchor="w")
        ttk.Label(outer, textvariable=self.stats, style="Muted.TLabel").pack(anchor="w", pady=(4, 14))
        panes = ttk.Panedwindow(outer, orient="horizontal")
        panes.pack(fill="both", expand=True)
        left, right = ttk.Frame(panes), ttk.Frame(panes)
        panes.add(left, weight=3)
        panes.add(right, weight=2)
        ttk.Label(left, text="坐标预览", font=("Microsoft YaHei UI", 14, "bold")).pack(anchor="w")
        ttk.Label(left, text="导入游戏横屏截图 → 选择目标 → 在图上点击定位", style="Muted.TLabel").pack(anchor="w", pady=(4, 8))
        editorbar = ttk.Frame(left)
        editorbar.pack(fill="x", pady=(0, 8))
        self.target_picker = ttk.Combobox(editorbar, textvariable=self.target, state="readonly", width=20)
        self.target_picker.pack(side="left", fill="x", expand=True)
        self.image_button = ttk.Button(editorbar, text="导入截图", command=self.import_image)
        self.image_button.pack(side="left", padx=(8, 0))
        self.canvas = tk.Canvas(left, bg=PANEL, highlightthickness=0, width=630, height=420)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda event: self.redraw())
        self.canvas.bind("<Button-1>", self.place_target)
        ttk.Label(left, text="图中坐标仅为示例；主机发送耗时不等于游戏端到端延迟。", style="Muted.TLabel", wraplength=620).pack(anchor="w", pady=(8, 0))
        ttk.Label(right, text="映射配置", font=("Microsoft YaHei UI", 14, "bold")).pack(anchor="w", padx=(12, 0))
        configbar = ttk.Frame(right, padding=(12, 8, 0, 8))
        configbar.pack(fill="x")
        self.load_button = ttk.Button(configbar, text="打开", command=self.load)
        self.load_button.pack(side="left")
        self.save_button = ttk.Button(configbar, text="另存为", command=self.save)
        self.save_button.pack(side="left", padx=6)
        self.validate_button = ttk.Button(configbar, text="应用编辑", command=self.apply_editor)
        self.validate_button.pack(side="right")
        self.editor = tk.Text(right, bg=PANEL, fg=INK, insertbackground=INK, relief="flat", font=("Consolas", 11), wrap="none", padx=12, pady=10, undo=True)
        self.editor.pack(fill="both", expand=True, padx=(12, 0))
        self.editor.bind("<<Modified>>", self._modified)
        footer = ttk.Frame(outer)
        footer.pack(fill="x", pady=(14, 0))
        ttk.Label(footer, text="手柄连接电脑 · iPad 通过数据线连接电脑 · F8 / Back + Start 停止", style="Muted.TLabel").pack(anchor="w")

    def _modified(self, event=None):
        if self.editor.edit_modified():
            self.calibrated.set(False)
            self.editor.edit_modified(False)

    def _profile(self) -> Profile:
        return Profile.from_dict(json.loads(self.editor.get("1.0", "end")))

    def _write(self, profile: Profile):
        self.editor.configure(state="normal")
        self.editor.delete("1.0", "end")
        self.editor.insert("1.0", json.dumps(profile.to_dict(), ensure_ascii=False, indent=2))
        self.editor.edit_modified(False)
        self.calibrated.set(False)
        names = ["left_stick.center"]
        if profile.right_stick:
            names.append("right_stick.center")
        names += [f"buttons.{key}" for key in sorted(profile.buttons)]
        self.target_picker.configure(values=names)
        if self.target.get() not in names:
            self.target.set(names[0])
        self.redraw()

    def _load(self, path: Path):
        try:
            self._write(Profile.load(path))
            self.path = path
        except Exception as exc:
            messagebox.showerror("配置无法读取", str(exc), parent=self.root)

    def load(self):
        path = filedialog.askopenfilename(filetypes=[("映射配置", "*.json")], parent=self.root)
        if path:
            self._load(Path(path))

    def save(self):
        try:
            profile = self._profile()
            path = filedialog.asksaveasfilename(defaultextension=".json", initialfile="private-nba2k-mini6.json", filetypes=[("映射配置", "*.json")], parent=self.root)
            if path:
                profile.save(path)
                self.path = Path(path)
                self.status.set(f"已保存：{path}")
        except Exception as exc:
            messagebox.showerror("配置错误", str(exc), parent=self.root)

    def apply_editor(self):
        try:
            profile = self._profile()
            self._write(profile)
            self.status.set("已应用配置。请确认图中的按钮坐标与横屏方向。")
        except Exception as exc:
            messagebox.showerror("配置错误", str(exc), parent=self.root)

    def import_image(self):
        path = filedialog.askopenfilename(filetypes=[("截图", "*.png *.jpg *.jpeg")], parent=self.root)
        if path:
            from PIL import Image, ImageOps
            try:
                with Image.open(path) as source:
                    self._source_image = ImageOps.exif_transpose(source).convert("RGB")
                self.redraw()
            except Exception as exc:
                messagebox.showerror("截图无法读取", str(exc), parent=self.root)

    def place_target(self, event):
        if self.worker and self.worker.is_alive():
            return
        x0, y0, width, height = self._canvas_rect
        x, y = (event.x - x0) / width, (event.y - y0) / height
        if not (0 <= x <= 1 and 0 <= y <= 1):
            return
        try:
            data = self._profile().to_dict()
            group, key = self.target.get().split(".", 1)
            data[group][key] = [round(x, 5), round(y, 5)]
            self._write(Profile.from_dict(data))
            self.status.set(f"已定位 {self.target.get()}：({x:.3f}, {y:.3f})；记得另存为。")
        except Exception as exc:
            self.status.set(f"定位未应用：{exc}")

    def redraw(self):
        self.canvas.delete("all")
        try:
            profile = self._profile()
        except Exception:
            return
        cw, ch = max(1, self.canvas.winfo_width()), max(1, self.canvas.winfo_height())
        aspect = (2266 / 1488) if profile.orientation != "portrait" else (1488 / 2266)
        if self._source_image is not None:
            aspect = self._source_image.width / self._source_image.height
        width, height = min(cw - 24, (ch - 24) * aspect), min(ch - 24, (cw - 24) / aspect)
        width, height = max(1, width), max(1, height)
        x0, y0 = (cw - width) / 2, (ch - height) / 2
        self._canvas_rect = (x0, y0, width, height)
        self.canvas.create_rectangle(x0, y0, x0 + width, y0 + height, fill="#1e3544", outline="#456170")
        if self._source_image is not None:
            from PIL import Image, ImageTk
            self._preview_image = ImageTk.PhotoImage(self._source_image.resize((round(width), round(height)), Image.Resampling.LANCZOS))
            self.canvas.create_image(x0, y0, anchor="nw", image=self._preview_image)
        else:
            for fraction in (0.25, 0.5, 0.75):
                self.canvas.create_line(x0 + width * fraction, y0, x0 + width * fraction, y0 + height, fill="#2e4a5b")
                self.canvas.create_line(x0, y0 + height * fraction, x0 + width, y0 + height * fraction, fill="#2e4a5b")
            self.canvas.create_text(x0 + width / 2, y0 + height / 2, text="导入游戏截图，校准按钮位置\n示例坐标尚未验证", fill=MUTED, font=("Microsoft YaHei UI", 13), justify="center")
        for name, stick in (("L", profile.left_stick), ("R", profile.right_stick)):
            if stick is None:
                continue
            cx, cy = x0 + stick.center.x * width, y0 + stick.center.y * height
            rx, ry = stick.radius.x * width, stick.radius.y * height
            self.canvas.create_oval(cx-rx, cy-ry, cx+rx, cy+ry, outline=ACCENT, width=2)
            self.canvas.create_text(cx, cy, text=name, fill=ACCENT, font=("Consolas", 14, "bold"))
        for name, point in profile.buttons.items():
            x, y = x0 + point.x * width, y0 + point.y * height
            self.canvas.create_oval(x-14, y-14, x+14, y+14, fill=BG, outline=ACCENT, width=2)
            self.canvas.create_text(x, y, text=name.upper(), fill=ACCENT, font=("Consolas", 10, "bold"))
        if self.latest:
            for contact in self.latest.active:
                u, v = contact.x/65535, contact.y/65535
                if profile.orientation == "landscape-left":
                    x, y = v, 1-u
                elif profile.orientation == "landscape-right":
                    x, y = 1-v, u
                else:
                    x, y = u, v
                x, y = x0 + x * width, y0 + y * height
                self.canvas.create_oval(x-6, y-6, x+6, y+6, fill="#ffb873", outline="")

    def detect(self):
        self.detect_button.configure(state="disabled")
        self.status.set("只读检测中，不会发送触摸…")

        def work():
            try:
                self.events.put(("doctor", asyncio.run(doctor())))
            except Exception as exc:
                self.events.put(("error", str(exc)))
            finally:
                self.events.put(("detected", None))
        threading.Thread(target=work, daemon=True).start()

    def start(self):
        if self.worker and self.worker.is_alive():
            return
        try:
            profile = self._profile()
            live, udid, index = self.mode.get() == "真实输出", self.udid.get().strip(), int(self.slot.get())
            if live and (not udid or not self.calibrated.get()):
                self.status.set("真实输出需要选择 iPad UDID，并先校准当前配置与横屏方向。")
                return
            if not XInputReader(index).read().connected:
                self.status.set("该槽位没有手柄。请将光剑 Plus 以 PC/XInput 模式连接电脑，再检测设备。")
                return
        except Exception as exc:
            self.status.set(str(exc))
            return
        self.stop_event = threading.Event()
        self._set_running(True)
        self.status.set("正在建立 iPad 开发者连接…" if live else "模拟模式启动；不会控制 iPad。")

        async def run():
            def status(value):
                self.events.put(("status", value))
            if live:
                async with open_coredevice(udid) as backend:
                    await run_mapping(profile, XInputReader(index), backend, self.stop_event, status, emergency=emergency_pressed)
            else:
                await run_mapping(profile, XInputReader(index), DryRunBackend(), self.stop_event, status, emergency=emergency_pressed)

        def work():
            try:
                asyncio.run(run())
            except Exception as exc:
                self.events.put(("error", f"{type(exc).__name__}: {exc}"))
            finally:
                self.events.put(("done", None))
        self.worker = threading.Thread(target=work, daemon=False)
        self.worker.start()

    def _set_running(self, running: bool):
        for button in (self.start_button, self.load_button, self.save_button, self.image_button, self.validate_button, self.detect_button):
            button.configure(state="disabled" if running else "normal")
        self.editor.configure(state="disabled" if running else "normal")
        self.mode_picker.configure(state="disabled" if running else "readonly")
        self.calibration_check.configure(state="disabled" if running else "normal")

    def stop(self):
        self.stop_event.set()
        if self.worker and self.worker.is_alive():
            self.status.set("正在停止并释放触点…")

    def _poll(self):
        while not self.events.empty():
            kind, value = self.events.get()
            if kind == "status":
                self.latest = value
                self.status.set(value.message)
                self.stats.set(f"触点 {len(value.active)}/5  ·  帧 {value.frames}  ·  主机发送 {value.send_ms:.2f} ms  ·  采样间隔 {value.interval_ms:.1f} ms  ·  未采纳 {', '.join(value.dropped) or '无'}")
                self.redraw()
            elif kind == "doctor":
                devices, controllers = value.get("devices", []), value.get("controllers", [])
                self.device_picker.configure(values=[d["udid"] for d in devices])
                if len(devices) == 1:
                    self.udid.set(devices[0]["udid"])
                if controllers:
                    self.slot.set(str(controllers[0]["index"]))
                self.status.set(f"手柄 {len(controllers)} 个，iPad/iPhone {len(devices)} 台。" + (" 未看到 USB 设备，请连接数据线并信任电脑。" if not devices else ""))
                self.stats.set(" · ".join(f"{k}: {v}" for k, v in value.items() if k.endswith("error")) or "依赖接口已检查；设备触摸和游戏操作仍待实测。")
                disabled = [d for d in devices if d.get("developer_mode") is False]
                if disabled:
                    self.status.set(f"已连接 {disabled[0].get('ProductType', 'iPad')}，系统 {disabled[0].get('ProductVersion', '')}。请先在 iPad 开启开发者模式，重启后确认。")
            elif kind == "detected":
                self.detect_button.configure(state="normal")
            elif kind == "error":
                self.status.set(value)
            elif kind == "done":
                self.latest = None
                self._set_running(False)
                if self.status.get() in ("映射运行中", "正在停止并释放触点…"):
                    self.status.set("映射已停止。")
                self.redraw()
        if self._closing and (not self.worker or not self.worker.is_alive()):
            self.root.destroy()
            return
        self.root.after(80, self._poll)

    def _close(self):
        self._closing = True
        self.stop()
        if not self.worker or not self.worker.is_alive():
            self.root.destroy()


def launch(profile_path: Path):
    root = tk.Tk()
    MapperWindow(root, profile_path)
    root.mainloop()
