"""`[image /path]` markers in tool results, turned into real images on the wire.

History stays plain text, which keeps sessions small and every other module
unaware of images. Only files omega itself stored are honoured: a marker in
remote content must not be able to send an arbitrary local file anywhere."""
from __future__ import annotations

import base64
import re
from pathlib import Path

_MARKER = re.compile(r"\[image (/[^\]\n]+\.(png|jpe?g|gif|webp))\]")


def find(text: str) -> list[tuple[str, str]]:
    """(media type, base64) for each stored image the text points at."""
    from .. import artifacts
    out = []
    for path, suffix in _MARKER.findall(text):
        file = Path(path).resolve()
        if file.is_relative_to(artifacts.DIR.resolve()) and file.is_file():
            kind = "jpeg" if suffix == "jpg" else suffix
            out.append((f"image/{kind}", base64.b64encode(file.read_bytes()).decode()))
    return out
