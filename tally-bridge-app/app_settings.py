"""Persistent settings for the PVS Tally Bridge tray app (Windows)."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

APP_NAME = "PVS-Tally-Bridge"
REGISTRY_RUN_VALUE = "PVS-Tally-Bridge"


def _settings_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / APP_NAME


def settings_path() -> Path:
    return _settings_dir() / "settings.json"


@dataclass
class BridgeSettings:
    bridge_host: str = "127.0.0.1"
    bridge_port: int = 17412
    tally_url: str = "http://127.0.0.1:9000"
    bridge_token: str = ""
    default_company: str = ""
    start_on_login: bool = False
    auto_start_bridge: bool = True

    def bridge_url(self) -> str:
        return f"http://{self.bridge_host}:{self.bridge_port}"

    def apply_env(self) -> None:
        os.environ["TALLY_BRIDGE_HOST"] = self.bridge_host.strip() or "127.0.0.1"
        os.environ["TALLY_BRIDGE_PORT"] = str(self.bridge_port or 17412)
        os.environ["TALLY_SERVER_URL"] = (self.tally_url or "http://127.0.0.1:9000").rstrip("/")
        token = (self.bridge_token or "").strip()
        if token:
            os.environ["TALLY_BRIDGE_TOKEN"] = token
        else:
            os.environ.pop("TALLY_BRIDGE_TOKEN", None)
        company = (self.default_company or "").strip()
        if company:
            os.environ["TALLY_DEFAULT_COMPANY"] = company
        else:
            os.environ.pop("TALLY_DEFAULT_COMPANY", None)


def load_settings() -> BridgeSettings:
    path = settings_path()
    if not path.is_file():
        return BridgeSettings()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return BridgeSettings(
            bridge_host=str(raw.get("bridge_host", "127.0.0.1")),
            bridge_port=int(raw.get("bridge_port", 17412)),
            tally_url=str(raw.get("tally_url", "http://127.0.0.1:9000")),
            bridge_token=str(raw.get("bridge_token", "")),
            default_company=str(raw.get("default_company", "")),
            start_on_login=bool(raw.get("start_on_login", False)),
            auto_start_bridge=bool(raw.get("auto_start_bridge", True)),
        )
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return BridgeSettings()


def save_settings(settings: BridgeSettings) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")


def executable_path() -> str:
    if getattr(sys, "frozen", False):
        return sys.executable
    return str(Path(__file__).resolve().parent / "tray_app.py")


def set_start_on_login(enabled: bool) -> None:
    if sys.platform != "win32":
        return
    try:
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        )
        if enabled:
            exe = executable_path()
            if exe.lower().endswith(".py"):
                # Dev mode: register pythonw + script
                pythonw = Path(sys.executable).with_name("pythonw.exe")
                cmd = f'"{pythonw}" "{exe}"'
            else:
                cmd = f'"{exe}"'
            winreg.SetValueEx(key, REGISTRY_RUN_VALUE, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(key, REGISTRY_RUN_VALUE)
            except FileNotFoundError:
                pass
        winreg.CloseKey(key)
    except OSError:
        pass


def sync_start_on_login(settings: BridgeSettings) -> None:
    set_start_on_login(settings.start_on_login)
