"""Convert the Dhuruvah Apps SVG logo to a Windows ICO file."""
from __future__ import annotations

from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent
PNG_PATH = ROOT / "dhuruvah_apps_logo.png"
ICO_PATH = ROOT / "DhuruvahApps.ico"


def main() -> None:
    image = Image.open(PNG_PATH).convert("RGBA")
    image.save(
        ICO_PATH,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    print(f"[Logo] Created {ICO_PATH}")


if __name__ == "__main__":
    main()
