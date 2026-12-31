"""python -m workbench.render pages|thumb <file> <folder> [first page] [how many]

Draws a file as JPEG pictures. A program of its own, so a broken file can take down this and not the service.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PAGE_WIDTH = 1600
MAX_HEIGHT = 6000
THUMB = 240


def _save(picture, path: Path):
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    picture.convert("RGB").save(tmp, "JPEG", quality=82)
    os.replace(tmp, path)


def pages(source: Path, folder: Path, first: int, count: int):
    import pypdfium2

    pdf = pypdfium2.PdfDocument(source)
    for number in range(first, min(first + count, len(pdf) + 1)):
        page = pdf[number - 1]
        width, height = page.get_size()
        scale = min(PAGE_WIDTH / max(width, 1), MAX_HEIGHT / max(height, 1))
        _save(page.render(scale=scale).to_pil(), folder / f"{number}.jpg")
        page.close()
    (folder / "count").write_text(str(len(pdf)))


def thumb(source: Path, folder: Path):
    from PIL import Image, ImageOps

    with Image.open(source) as picture:
        picture.draft("RGB", (THUMB * 2, THUMB * 2))  # reads big photos at a fraction of the size
        small = ImageOps.exif_transpose(picture).convert("RGBA")
        small.thumbnail((THUMB, THUMB))
        sheet = Image.new("RGBA", small.size, "white")
        sheet.alpha_composite(small)
        _save(sheet, folder / "thumb.jpg")


if __name__ == "__main__":
    what, file, target, *numbers = sys.argv[1:]
    {"pages": pages, "thumb": thumb}[what](Path(file), Path(target), *map(int, numbers))
