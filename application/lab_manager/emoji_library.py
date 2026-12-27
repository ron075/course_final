"""Emoji library backed by the OpenMoji (CC-BY-SA 4.0) SVG asset pack.

OpenMoji stores one SVG per emoji, named by its hex Unicode codepoint(s)
(e.g. ``1F600.svg`` or ``1F3F4-200D-2642-FE0F-20E3.svg``). This module:

  * converts those filenames back into real Unicode emoji characters,
  * renders them to ``QIcon`` objects so the picker shows colourful,
    Android-style emoji instead of monochrome system glyphs,
  * classifies every emoji into Android-style categories.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

ASSET_DIR = Path(__file__).resolve().parent / "assets" / "emoji"


def filename_to_character(spec: str) -> str:
    """Convert an OpenMoji filename codepoint spec to Unicode characters."""
    try:
        codepoints = [int(part, 16) for part in spec.split("-") if part]
    except ValueError:
        return ""
    return "".join(chr(cp) for cp in codepoints)


def character_to_filename(character: str) -> str:
    """Return the OpenMoji filename stem for an emoji character."""
    return "-".join(f"{ord(ch):X}" for ch in character)


@lru_cache(maxsize=1)
def all_codepoints() -> tuple[str, ...]:
    """Return every emoji codepoint filename available on disk, sorted."""
    if not ASSET_DIR.is_dir():
        return ()
    return tuple(sorted(p.stem for p in ASSET_DIR.glob("*.svg")))


@lru_cache(maxsize=4096)
def _render_pixmap(character: str, size: int):
    from PySide6.QtGui import QPixmap
    from PySide6.QtCore import Qt, QRectF
    from PySide6.QtSvg import QSvgRenderer

    if not character:
        return QPixmap()
    svg_path = ASSET_DIR / f"{character_to_filename(character)}.svg"
    if not svg_path.is_file():
        return QPixmap()
    from PySide6.QtGui import QPainter

    renderer = QSvgRenderer(str(svg_path))
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return pixmap


def render_pixmap(character: str, size: int = 48):
    """Render an emoji character to a QPixmap (empty if not in the pack)."""
    return _render_pixmap(character, size)


def render_icon(character: str, size: int = 48):
    """Render an emoji character to a QIcon."""
    from PySide6.QtGui import QIcon

    pixmap = _render_pixmap(character, size)
    if pixmap.isNull():
        return QIcon()
    return QIcon(pixmap)


# ---------------------------------------------------------------------------
# Category classification (Android-style groups)
# ---------------------------------------------------------------------------

def classify(character: str) -> str:
    """Return the Android-style category name for an emoji character."""
    if not character:
        return "Objects"
    cp = ord(character[0])
    if 0x1F1E6 <= cp <= 0x1F1FF:
        return "Flags"
    if 0x1F600 <= cp <= 0x1F64F:
        return "Smileys & People"
    if 0x1F300 <= cp <= 0x1F320:
        return "Animals & Nature"
    if 0x1F400 <= cp <= 0x1F4FF:
        return "Animals & Nature"
    if 0x1F321 <= cp <= 0x1F37F:
        return "Food & Drink"
    if 0x1F380 <= cp <= 0x1F3FF:
        return "Activities"
    if 0x1F900 <= cp <= 0x1F9FF:
        return "Objects"
    if 0x1FA00 <= cp <= 0x1FAFF:
        return "Objects"
    if 0x2600 <= cp <= 0x27BF:
        return "Symbols"
    if cp in (0x2B06, 0x2B07, 0x2B50, 0x3030, 0x303D, 0x203C, 0x2049,
              0x2028, 0x2026, 0x00A9, 0x00AE, 0x2122, 0x2139):
        return "Symbols"
    return "Objects"


# Android-style category order shown in the picker.
CATEGORY_ORDER = (
    "Frequently used",
    "Smileys & People",
    "Animals & Nature",
    "Food & Drink",
    "Activities",
    "Objects",
    "Symbols",
    "Flags",
)

# A representative icon character for each category (used on the tab button).
CATEGORY_ICON = {
    "Frequently used": "\U0001F552",
    "Smileys & People": "\U0001F600",
    "Animals & Nature": "\U0001F43B",
    "Food & Drink": "\U0001F354",
    "Activities": "\u26BD",
    "Objects": "\U0001F4A1",
    "Symbols": "\u2764",
    "Flags": "\U0001F3F4",
}


def build_category_index() -> dict[str, list[str]]:
    """Return every emoji character grouped by Android-style category."""
    grouped: dict[str, list[str]] = {name: [] for name in CATEGORY_ORDER}
    for spec in all_codepoints():
        character = filename_to_character(spec)
        if not character:
            continue
        category = classify(character)
        grouped.setdefault(category, []).append(character)
    return grouped