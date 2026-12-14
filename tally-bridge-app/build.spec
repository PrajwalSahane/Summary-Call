# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for PVS Tally Bridge tray agent.
# Build: pyinstaller build.spec  (or .\build.ps1)

from pathlib import Path

block_cipher = None
root = Path(SPECPATH)

a = Analysis(
    ["tray_app.py"],
    pathex=[str(root)],
    binaries=[],
    datas=[
        (str(root / "assets" / "icon.ico"), "assets"),
    ],
    hiddenimports=[
        "uvicorn.logging",
        "uvicorn.loops",
        "uvicorn.loops.auto",
        "uvicorn.protocols",
        "uvicorn.protocols.http",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan",
        "uvicorn.lifespan.on",
        "httptools",
        "watchfiles",
        "websockets",
        "anyio",
        "anyio._backends",
        "anyio._backends._asyncio",
        "pydantic",
        "pydantic.deprecated",
        "pydantic.deprecated.decorator",
        "email_validator",
        "bridge_server",
        "app_settings",
        "cloud_posting",
        "posting_guard",
        "posting_journal",
        "reconcile",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PVS-Tally-Bridge",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(root / "assets" / "icon.ico") if (root / "assets" / "icon.ico").is_file() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="PVS-Tally-Bridge",
)
