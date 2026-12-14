"""
GodValley Tally Bridge — Windows tray agent.

Runs the FastAPI bridge in the background with a system-tray icon and a small
status/settings window. Dev: python tray_app.py
Packaged: PVS-Tally-Bridge.exe (PyInstaller)
"""
from __future__ import annotations

import importlib
import os
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable, Optional

# Settings must be applied before bridge_server is imported (module-level env reads).
from app_settings import (
    APP_NAME,
    BridgeSettings,
    load_settings,
    save_settings,
    sync_start_on_login,
)

_settings = load_settings()
_settings.apply_env()

import httpx  # noqa: E402
import pystray  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

import bridge_server  # noqa: E402

# ---------------------------------------------------------------------------
# Bridge server lifecycle (uvicorn in background thread)
# ---------------------------------------------------------------------------

_server_thread: Optional[threading.Thread] = None
_uvicorn_server = None
_server_lock = threading.Lock()
_bridge_running = False


def _is_bridge_running() -> bool:
    return _bridge_running


def start_bridge() -> tuple[bool, str]:
    global _server_thread, _uvicorn_server, _bridge_running
    with _server_lock:
        if _bridge_running:
            return True, "Already running"
        settings = load_settings()
        settings.apply_env()
        importlib.reload(bridge_server)

        import uvicorn

        host = os.environ.get("TALLY_BRIDGE_HOST", "127.0.0.1")
        port = int(os.environ.get("TALLY_BRIDGE_PORT", "17412"))
        config = uvicorn.Config(
            bridge_server.app,
            host=host,
            port=port,
            log_level="warning",
            access_log=False,
        )
        _uvicorn_server = uvicorn.Server(config)

        def _run() -> None:
            global _bridge_running
            _bridge_running = True
            try:
                _uvicorn_server.run()
            finally:
                _bridge_running = False

        _server_thread = threading.Thread(target=_run, name="bridge-uvicorn", daemon=True)
        _server_thread.start()
        # Brief wait for bind
        for _ in range(30):
            if _bridge_running:
                try:
                    r = httpx.get(f"http://{host}:{port}/health", timeout=0.5)
                    if r.status_code == 200:
                        return True, "Started"
                except httpx.HTTPError:
                    pass
            time.sleep(0.1)
        if _bridge_running:
            return True, "Started (health pending)"
        return False, "Failed to start bridge"


def stop_bridge() -> tuple[bool, str]:
    global _uvicorn_server, _bridge_running
    with _server_lock:
        if not _bridge_running or _uvicorn_server is None:
            return True, "Already stopped"
        _uvicorn_server.should_exit = True
        if _server_thread:
            _server_thread.join(timeout=5.0)
        _uvicorn_server = None
        _bridge_running = False
        return True, "Stopped"


# ---------------------------------------------------------------------------
# Status polling
# ---------------------------------------------------------------------------

_tally_status = "Unknown"
_tally_detail = ""
_status_callbacks: list[Callable[[], None]] = []
_poll_stop = threading.Event()


def _poll_status_loop() -> None:
    global _tally_status, _tally_detail
    while not _poll_stop.is_set():
        settings = load_settings()
        base = settings.bridge_url()
        if not _is_bridge_running():
            _tally_status = "Bridge stopped"
            _tally_detail = ""
        else:
            try:
                headers = {}
                token = (settings.bridge_token or "").strip()
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                r = httpx.post(
                    f"{base}/tally/ping",
                    json={"tally_url": settings.tally_url},
                    headers=headers,
                    timeout=12.0,
                )
                if r.status_code == 401:
                    _tally_status = "Auth error"
                    _tally_detail = "Check bridge token in Settings"
                elif r.status_code == 200:
                    data = r.json()
                    if data.get("ok"):
                        n = data.get("company_count", 0)
                        _tally_status = f"Connected ({n} companies)" if n else "Connected"
                        _tally_detail = ", ".join(data.get("companies") or [])[:120]
                    else:
                        _tally_status = "Tally unreachable"
                        _tally_detail = f"HTTP {data.get('tally_http_status', '?')}"
                else:
                    _tally_status = "Error"
                    _tally_detail = f"HTTP {r.status_code}"
            except httpx.ConnectError:
                _tally_status = "Bridge not responding"
                _tally_detail = base
            except httpx.HTTPError as exc:
                _tally_status = "Check failed"
                _tally_detail = str(exc)[:80]
        for cb in list(_status_callbacks):
            try:
                cb()
            except Exception:
                pass
        _poll_stop.wait(8.0)


# ---------------------------------------------------------------------------
# Tray icon
# ---------------------------------------------------------------------------

def _make_icon_image(running: bool, tally_ok: bool) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    bg = (34, 139, 84, 255) if (running and tally_ok) else (90, 98, 110, 255)
    if running and not tally_ok and _tally_status not in ("Bridge stopped", "Unknown"):
        bg = (200, 140, 40, 255)
    draw.ellipse((4, 4, size - 4, size - 4), fill=bg)
    draw.text((18, 16), "P", fill=(255, 255, 255, 255))
    return img


def _icon_path() -> Optional[str]:
    base = getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)
    for name in ("icon.ico", "assets/icon.ico"):
        p = Path(base) / name
        if p.is_file():
            return str(p)
    return None


def _load_tray_icon(running: bool, tally_ok: bool) -> Image.Image:
    path = _icon_path()
    if path:
        try:
            return Image.open(path).convert("RGBA")
        except OSError:
            pass
    return _make_icon_image(running, tally_ok)


# ---------------------------------------------------------------------------
# Tkinter status / settings window (main thread)
# ---------------------------------------------------------------------------

_tk_root: Optional[tk.Tk] = None


def _ui(callable_: Callable[[], None]) -> None:
    """Schedule UI work on the tkinter main thread."""
    if _tk_root and _tk_root.winfo_exists():
        _tk_root.after(0, callable_)


class StatusWindow:
    def __init__(self, on_change: Callable[[], None]) -> None:
        self._on_change = on_change
        self.win: Optional[tk.Toplevel] = None
        self._vars: dict = {}

    def show(self) -> None:
        if self.win and self.win.winfo_exists():
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
            self.refresh()
            return
        self._build()

    def _build(self) -> None:
        assert _tk_root is not None
        self.win = tk.Toplevel(_tk_root)
        self.win.title("GodValley Tally Bridge")
        self.win.geometry("400x300")
        self.win.minsize(360, 260)
        self.win.configure(bg="#f4f5f7")

        style = ttk.Style()
        if sys.platform == "win32":
            style.theme_use("vista")
        style.configure("Title.TLabel", font=("Segoe UI", 11, "bold"))
        style.configure("Muted.TLabel", foreground="#5c6370")

        outer = ttk.Frame(self.win, padding=16)
        outer.pack(fill=tk.BOTH, expand=True)

        ttk.Label(outer, text="GodValley Tally Bridge", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(
            outer,
            text="Local agent between your browser and Tally",
            style="Muted.TLabel",
        ).pack(anchor=tk.W, pady=(0, 12))

        grid = ttk.Frame(outer)
        grid.pack(fill=tk.X, pady=4)
        labels = ("Bridge", "Tally", "URL")
        for i, label in enumerate(labels):
            ttk.Label(grid, text=f"{label}:", width=8).grid(row=i, column=0, sticky=tk.W, pady=3)
            var = tk.StringVar(value="—")
            self._vars[label.lower()] = var
            ttk.Label(grid, textvariable=var).grid(row=i, column=1, sticky=tk.W, pady=3)

        btn_row = ttk.Frame(outer)
        btn_row.pack(fill=tk.X, pady=(16, 8))
        ttk.Button(btn_row, text="Start", command=self._start).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_row, text="Stop", command=self._stop).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_row, text="Settings…", command=self._settings).pack(side=tk.LEFT)

        self.win.protocol("WM_DELETE_WINDOW", self._hide)
        self.refresh()

    def _hide(self) -> None:
        if self.win:
            self.win.withdraw()

    def refresh(self) -> None:
        if not self.win or not self.win.winfo_exists():
            return
        settings = load_settings()
        running = _is_bridge_running()
        self._vars["bridge"].set("Running" if running else "Stopped")
        self._vars["tally"].set(_tally_status)
        self._vars["url"].set(settings.bridge_url())
        self._on_change()

    def _start(self) -> None:
        def work() -> None:
            ok, msg = start_bridge()
            if not ok:
                messagebox.showerror("GodValley Tally Bridge", msg, parent=self.win)
            self.refresh()
            self._on_change()

        threading.Thread(target=work, daemon=True).start()

    def _stop(self) -> None:
        def work() -> None:
            stop_bridge()
            self.refresh()
            self._on_change()

        threading.Thread(target=work, daemon=True).start()

    def _settings(self) -> None:
        assert self.win is not None
        SettingsDialog(self.win, on_saved=lambda: (self.refresh(), self._on_change()))

    def destroy(self) -> None:
        if self.win:
            self.win.destroy()
            self.win = None


class SettingsDialog:
    def __init__(self, parent: tk.Misc, on_saved: Callable[[], None]) -> None:
        self._on_saved = on_saved
        s = load_settings()
        self.win = tk.Toplevel(parent)
        self.win.title("Settings")
        self.win.geometry("400x320")
        self.win.transient(parent)
        self.win.grab_set()

        frm = ttk.Frame(self.win, padding=16)
        frm.pack(fill=tk.BOTH, expand=True)

        fields = [
            ("Tally URL", "tally_url", s.tally_url),
            ("Bridge host", "bridge_host", s.bridge_host),
            ("Bridge port", "bridge_port", str(s.bridge_port)),
            ("Pairing token (required)", "bridge_token", s.bridge_token),
            ("Default company hint", "default_company", s.default_company),
        ]
        self._entries: dict[str, tk.Entry] = {}
        for i, (label, key, val) in enumerate(fields):
            ttk.Label(frm, text=label).grid(row=i, column=0, sticky=tk.W, pady=4)
            e = ttk.Entry(frm, width=36)
            e.insert(0, val)
            e.grid(row=i, column=1, sticky=tk.EW, pady=4, padx=(8, 0))
            self._entries[key] = e

        self._login_var = tk.BooleanVar(value=s.start_on_login)
        ttk.Checkbutton(
            frm, text="Start on Windows login", variable=self._login_var
        ).grid(row=len(fields), column=0, columnspan=2, sticky=tk.W, pady=(8, 4))

        self._auto_var = tk.BooleanVar(value=s.auto_start_bridge)
        ttk.Checkbutton(
            frm, text="Start bridge when app opens", variable=self._auto_var
        ).grid(row=len(fields) + 1, column=0, columnspan=2, sticky=tk.W, pady=4)

        frm.columnconfigure(1, weight=1)
        btns = ttk.Frame(frm)
        btns.grid(row=len(fields) + 2, column=0, columnspan=2, sticky=tk.E, pady=(16, 0))
        ttk.Button(btns, text="Cancel", command=self.win.destroy).pack(side=tk.RIGHT, padx=(8, 0))
        ttk.Button(btns, text="Save", command=self._save).pack(side=tk.RIGHT)

    def _save(self) -> None:
        try:
            port = int(self._entries["bridge_port"].get().strip() or "17412")
        except ValueError:
            messagebox.showerror("Settings", "Bridge port must be a number.", parent=self.win)
            return
        if not (1 <= port <= 65535):
            messagebox.showerror("Settings", "Bridge port must be 1–65535.", parent=self.win)
            return

        new_settings = BridgeSettings(
            bridge_host=self._entries["bridge_host"].get().strip() or "127.0.0.1",
            bridge_port=port,
            tally_url=self._entries["tally_url"].get().strip() or "http://127.0.0.1:9000",
            bridge_token=self._entries["bridge_token"].get().strip(),
            default_company=self._entries["default_company"].get().strip(),
            start_on_login=self._login_var.get(),
            auto_start_bridge=self._auto_var.get(),
        )
        try:
            new_settings.apply_env()
        except ValueError as exc:
            messagebox.showerror('Settings', str(exc), parent=self.win)
            return
        save_settings(new_settings)
        sync_start_on_login(new_settings)
        new_settings.apply_env()
        importlib.reload(bridge_server)

        was_running = _is_bridge_running()
        if was_running:
            stop_bridge()
            start_bridge()

        self.win.destroy()
        self._on_saved()


# ---------------------------------------------------------------------------
# Tray menu + main
# ---------------------------------------------------------------------------

_tray_icon: Optional[pystray.Icon] = None
_status_window = StatusWindow(on_change=lambda: _update_tray_icon())


def _update_tray_icon() -> None:
    if not _tray_icon:
        return
    running = _is_bridge_running()
    tally_ok = _tally_status.startswith("Connected")
    _tray_icon.icon = _load_tray_icon(running, tally_ok)
    _tray_icon.title = f"GodValley Tally Bridge — {'Running' if running else 'Stopped'}"


def _quit_app(icon: pystray.Icon, _item: pystray.MenuItem) -> None:
    _poll_stop.set()
    stop_bridge()
    _ui(_status_window.destroy)
    icon.stop()
    if _tk_root:
        _ui(_tk_root.quit)


def _menu_start(_icon: pystray.Icon, _item: pystray.MenuItem) -> None:
    def work() -> None:
        start_bridge()
        _ui(_status_window.refresh)
        _update_tray_icon()

    threading.Thread(target=work, daemon=True).start()


def _menu_stop(_icon: pystray.Icon, _item: pystray.MenuItem) -> None:
    def work() -> None:
        stop_bridge()
        _ui(_status_window.refresh)
        _update_tray_icon()

    threading.Thread(target=work, daemon=True).start()


def _menu_show(_icon: pystray.Icon, _item: pystray.MenuItem) -> None:
    _ui(_status_window.show)


def _menu_settings(_icon: pystray.Icon, _item: pystray.MenuItem) -> None:
    def work() -> None:
        if not _status_window.win or not _status_window.win.winfo_exists():
            _status_window.show()
        _status_window._settings()

    _ui(work)


def _build_menu() -> pystray.Menu:
    def status_text(item: pystray.MenuItem) -> str:
        _ = item
        return f"Bridge: {'Running' if _is_bridge_running() else 'Stopped'}"

    def tally_text(item: pystray.MenuItem) -> str:
        _ = item
        return f"Tally: {_tally_status}"

    def url_text(item: pystray.MenuItem) -> str:
        _ = item
        return load_settings().bridge_url()

    return pystray.Menu(
        pystray.MenuItem(status_text, None, enabled=False),
        pystray.MenuItem(tally_text, None, enabled=False),
        pystray.MenuItem(url_text, None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Show window", _menu_show, default=True),
        pystray.MenuItem("Start bridge", _menu_start),
        pystray.MenuItem("Stop bridge", _menu_stop),
        pystray.MenuItem("Settings…", _menu_settings),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit", _quit_app),
    )


def _run_tray() -> None:
    global _tray_icon
    running = _is_bridge_running()
    icon_img = _load_tray_icon(running, False)
    _tray_icon = pystray.Icon(
        APP_NAME,
        icon_img,
        "GodValley Tally Bridge",
        menu=_build_menu(),
    )
    _tray_icon.run()


def main() -> None:
    global _tk_root

    def on_status_tick() -> None:
        _update_tray_icon()
        _ui(_status_window.refresh)

    _status_callbacks.append(on_status_tick)
    poll_thread = threading.Thread(target=_poll_status_loop, name="status-poll", daemon=True)
    poll_thread.start()

    settings = load_settings()
    sync_start_on_login(settings)
    if settings.auto_start_bridge:
        threading.Thread(target=start_bridge, name="bridge-autostart", daemon=True).start()

    _tk_root = tk.Tk()
    _tk_root.withdraw()
    _tk_root.title("GodValley Tally Bridge")

    threading.Thread(target=_run_tray, name="pystray", daemon=True).start()
    _tk_root.mainloop()


if __name__ == "__main__":
    main()
