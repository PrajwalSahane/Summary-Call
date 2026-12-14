"""Generate assets/icon.ico for the tray app and installer."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets" / "icon.ico"


def main() -> None:
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    margin = size // 16
    draw.ellipse((margin, margin, size - margin, size - margin), fill=(34, 139, 84, 255))
    draw.text((size // 2 - 36, size // 2 - 48), "PVS", fill=(255, 255, 255, 255))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT, format="ICO", sizes=[(256, 256), (64, 64), (32, 32), (16, 16)])
    print(f"Wrote {OUT}")


if __name__ == "__main__":
    main()
