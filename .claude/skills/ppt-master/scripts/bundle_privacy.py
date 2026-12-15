"""Replace past client names in the upload bundles (claude.ai, Claude Design, ChatGPT).

The rule documents keep client names as change history. The bundles are handed to
other people, so the builders call mask_tree() on the finished folder before
zipping it. Rule values, field names and identifiers are not touched.

Dependencies:
    None (standard library only)
"""
from __future__ import annotations

import re
from pathlib import Path

TEXT_SUFFIXES = {".md", ".json", ".py", ".txt", ".svg", ".html", ".css", ".yaml", ".yml"}
# Order matters: longer names first.
CLIENT_NAMES = (
    (re.compile(r"고객사 B|고객사 B|고객사 B|고객사 B|고객사 B(?!졸)"), "고객사 B"),
    (re.compile(r"ClientB|ClientB"), "ClientB"),
    (re.compile(r"(?<![A-Za-z])고객사 A(?![A-Za-z])"), "고객사 A"),
    (re.compile(r"(?<![A-Za-z])고객사 C(?![A-Za-z])"), "고객사 C"),
)


def mask_text(text: str) -> str:
    """Return text with every listed client name replaced by a neutral label."""
    for pattern, label in CLIENT_NAMES:
        text = pattern.sub(label, text)
    return text


def mask_tree(folder: Path) -> int:
    """Mask client names in every text file under folder; return the number of files changed."""
    changed = 0
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        raw = path.read_bytes().decode("utf-8")
        masked = mask_text(raw)
        if masked != raw:
            path.write_bytes(masked.encode("utf-8"))
            changed += 1
    return changed
