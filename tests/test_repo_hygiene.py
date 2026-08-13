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

# Sequences that appear when UTF-8 text is decoded as cp1252 and re-encoded as UTF-8. They are
# not otherwise plausible in English prose, so their presence means a file was double-encoded.
MOJIBAKE = ("â€", "Ã©", "Â§", "â†", "Ã¼")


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
        f"{path.relative_to(ROOT)} contains double-encoded sequences {found!r} — it was probably "
        "read as cp1252 and re-saved as UTF-8. Repair with text.encode('cp1252').decode('utf-8')."
    )
