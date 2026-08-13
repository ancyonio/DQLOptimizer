"""
Repository hygiene checks.

These guard defects that are invisible in review and easy to reintroduce with a careless editor
save — most of them have already happened once in this repository.

Run:  python -m pytest tests/ -q
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

TEXT_SUFFIXES = {".md", ".py", ".yml", ".yaml", ".json", ".toml", ".dql", ".sql", ".java", ".txt"}


def double_encoded(ch: str) -> str:
    """What `ch` looks like once its UTF-8 bytes have been decoded as cp1252.

    Derived rather than written out, so this file contains no mojibake of its own to trip over.
    """
    return ch.encode("utf-8").decode("cp1252")


# Punctuation this repository actually uses. Its double-encoded forms are not plausible in English
# prose, so finding one means a file was read as cp1252 and re-saved as UTF-8.
MOJIBAKE = tuple(double_encoded(c) for c in "—–§→“…")


def tracked_text_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    return [
        ROOT / line
        for line in out.splitlines()
        if line.strip() and Path(line).suffix.lower() in TEXT_SUFFIXES and (ROOT / line).exists()
    ]


@pytest.mark.parametrize("path", tracked_text_files(), ids=lambda p: str(p.relative_to(ROOT)))
def test_tracked_text_files_are_valid_utf8(path: Path):
    """A stray cp1252 byte renders as a replacement character on GitHub and breaks strict readers."""
    try:
        path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        pytest.fail(f"{path.relative_to(ROOT)} is not valid UTF-8: {exc}")


@pytest.mark.parametrize("path", tracked_text_files(), ids=lambda p: str(p.relative_to(ROOT)))
def test_tracked_text_files_are_not_double_encoded(path: Path):
    """Valid UTF-8 is not enough: double-encoded text decodes cleanly and still reads as garbage."""
    text = path.read_bytes().decode("utf-8", errors="replace")
    found = [seq for seq in MOJIBAKE if seq in text]
    assert not found, (
        f"{path.relative_to(ROOT)} contains {len(found)} double-encoded sequence(s) — it was "
        "probably read as cp1252 and re-saved as UTF-8. Repair with "
        "text.encode('cp1252').decode('utf-8')."
    )


def test_the_detector_detects():
    """Guard the guard: the patterns must actually match real double-encoded text."""
    sample = "a rule engine — reproducible".encode("utf-8").decode("cp1252")
    assert any(seq in sample for seq in MOJIBAKE)
    assert not any(seq in "a rule engine — reproducible" for seq in MOJIBAKE)
