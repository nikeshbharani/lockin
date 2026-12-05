"""Generates lockin.png and lockin.ico: the TUI's done checkbox "[✓]" drawn with the terminal font
(JetBrainsMono Nerd Font, bold, as the TUI shows it), violet brackets and a green tick on the TUI's dark grey,
in the exact terminal colours (xterm-256 141, 114, 235).

Needs ImageMagick (`magick`) and JetBrainsMono Nerd Font. Only needed to regenerate the icon: the generated
lockin.png / lockin.ico are committed, so building or installing LockIN doesn't need either.
"""
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

VIOLET = "#af87ff"  # xterm 141: the TUI accent (header, form titles)
GREEN = "#87d787"   # xterm 114: the TUI's done tick
TILE = "#262626"    # xterm 235: the TUI's bar background
FONT = "JetBrainsMono Nerd Font:style=Bold"

MASTER = 1024        # drawn large, then scaled down for each size
GLYPH_WIDTH = 0.70   # "[✓]" spans this share of the tile's width
CORNER = 0.22        # tile corner radius, as a share of its size


def run(*args: str) -> None:
    subprocess.run(["magick", *args], check=True)


def font_file() -> str:
    r = subprocess.run(["fc-match", "-f", "%{file}", FONT], capture_output=True, text=True, check=False)
    path = r.stdout.strip()
    if r.returncode != 0 or "JetBrains" not in path:
        sys.exit("JetBrainsMono Nerd Font (bold) isn't installed; it's the font the TUI's [✓] is drawn in.")
    return path


def ico(images: list[tuple[int, bytes]]) -> bytes:
    """An .ico holding PNG images (Windows Vista+), much smaller than ImageMagick's uncompressed 256px entry."""
    out = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    for size, data in images:
        out += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return out + b"".join(data for _, data in images)


def main() -> None:
    if not shutil.which("magick"):
        sys.exit("ImageMagick (`magick`) is needed to regenerate the icon.")
    here = Path(__file__).resolve().parent
    font = font_file()
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        # The tick is taken from the real "[✓]" so it sits exactly where the terminal puts it (ImageMagick drops
        # leading spaces, so " ✓ " can't be used to place it): draw "[✓]" in green, cut the bracket shapes out,
        # then lay violet brackets ("[ ]", same positions) on top.
        canvas = ["-size", "2400x1200", "xc:none", "-font", font, "-pointsize", "600"]
        run(*canvas, "-fill", GREEN, "-annotate", "+100+800", "[✓]", str(t / "all.png"))
        run(*canvas, "-fill", VIOLET, "-annotate", "+100+800", "[ ]", str(t / "brackets.png"))
        run(str(t / "all.png"), str(t / "brackets.png"), "-compose", "DstOut", "-composite", str(t / "tick.png"))
        run(str(t / "tick.png"), str(t / "brackets.png"), "-compose", "Over", "-composite",
            "-trim", "+repage", str(t / "raw.png"))
        width = int(MASTER * GLYPH_WIDTH)
        run(str(t / "raw.png"), "-resize", f"{width}x", str(t / "glyphs.png"))
        r = int(MASTER * CORNER)
        run("-size", f"{MASTER}x{MASTER}", "xc:none", "-fill", TILE,
            "-draw", f"roundrectangle 0,0,{MASTER - 1},{MASTER - 1},{r},{r}",
            str(t / "glyphs.png"), "-gravity", "center", "-composite", str(t / "master.png"))
        run(str(t / "master.png"), "-resize", "128x128", "-depth", "8", str(here / "lockin.png"))
        sizes = []
        for size in (16, 32, 48, 256):
            run(str(t / "master.png"), "-resize", f"{size}x{size}", "-depth", "8", str(t / f"{size}.png"))
            sizes.append((size, (t / f"{size}.png").read_bytes()))
        (here / "lockin.ico").write_bytes(ico(sizes))
    print("wrote lockin.png and lockin.ico")


if __name__ == "__main__":
    main()
