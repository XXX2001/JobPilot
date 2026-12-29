"""Split a grid screenshot into per-tile crops (Python port of Captain's
``cropTiles``).

The grid is one image; a crop is one cell. ``perTile`` and the band fallback
re-ask ask the model about a single clean tile, which is a far easier task than
locating a cell inside the whole grid. Needs Pillow.

The cell boundaries are rounded the same way Captain rounds them, so a tile
index here lines up with the same tile index everywhere else in the package.
"""

from __future__ import annotations

import io


def crop_tiles(png_bytes: bytes, dim: int) -> list[bytes]:
    """The ``dim*dim`` tiles of a grid PNG, row-major, each a PNG byte string.

    ``dim`` is 3 or 4. Raises ``ValueError`` when the image has no readable
    dimensions; lets Pillow's ``ImportError`` surface when Pillow is absent,
    because there is no per-tile path without it.
    """
    from PIL import Image

    image = Image.open(io.BytesIO(png_bytes))
    image.load()
    width, height = image.size
    if not width or not height:
        raise ValueError("could not read image dimensions")

    out: list[bytes] = []
    for row in range(dim):
        for col in range(dim):
            left = round(col * width / dim)
            top = round(row * height / dim)
            right = round((col + 1) * width / dim)
            bottom = round((row + 1) * height / dim)
            tile = image.crop((left, top, right, bottom))
            buffer = io.BytesIO()
            tile.save(buffer, format="PNG")
            out.append(buffer.getvalue())
    return out
