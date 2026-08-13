"""
Regression tests for the Copilot agent skills in .github/skills/.

Two things are checked:

  1. **Schema conformance.** A SKILL.md whose `name` is malformed or does not match its directory
     fails to load *silently* — Copilot simply never uses it, and nothing surfaces the problem.
  2. **No drift.** The rule index in dql-antipattern-catalogue is a projection of tools/rules.yaml
     and docs/dql-antipatterns.md. Duplication is acceptable only while something enforces it.

Run:  python -m pytest tests/ -q
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = ROOT / ".github" / "skills"

# https://docs.github.com/en/copilot/concepts/agents/about-agent-skills
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
NAME_MAX = 64
DESCRIPTION_MAX = 1024
KNOWN_KEYS = {
    "name", "description", "license", "argument-hint",
    "user-invocable", "disable-model-invocation", "context",
}

SKILL_FILES = sorted(SKILLS_DIR.glob("*/SKILL.md"))


def frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{path} does not start with YAML frontmatter"
    return yaml.safe_load(text.split("---", 2)[1])


def test_skills_directory_is_populated():
    assert SKILL_FILES, "no skills found under .github/skills/*/SKILL.md"


@pytest.mark.parametrize("path", SKILL_FILES, ids=lambda p: p.parent.name)
def test_skill_frontmatter_is_valid(path: Path):
    fm = frontmatter(path)
    assert isinstance(fm, dict), f"{path}: frontmatter is not a mapping"

    name = fm.get("name")
    assert name, f"{path}: `name` is required"
    assert NAME_RE.match(name), (
        f"{path}: name {name!r} must be lowercase letters, numbers and hyphens only — "
        "an invalid name fails to load silently"
    )
    assert len(name) <= NAME_MAX, f"{path}: name exceeds {NAME_MAX} characters"
    assert name == path.parent.name, (
        f"{path}: name {name!r} must match its directory {path.parent.name!r}"
    )

    description = fm.get("description")
    assert description, f"{path}: `description` is required — it is what Copilot matches against"
    assert len(description) <= DESCRIPTION_MAX, (
        f"{path}: description is {len(description)} characters, limit is {DESCRIPTION_MAX}"
    )
    assert "Use when" in description or "use when" in description, (
        f"{path}: the description must say when to use the skill, not only what it is — "
        "that is the whole basis on which the model decides to load it"
    )

    unknown = set(fm) - KNOWN_KEYS
    assert not unknown, f"{path}: unrecognized frontmatter keys {sorted(unknown)}"


@pytest.mark.parametrize("path", SKILL_FILES, ids=lambda p: p.parent.name)
def test_skill_relative_links_resolve(path: Path):
    """A skill that links to a moved file sends the agent to read nothing."""
    body = path.read_text(encoding="utf-8")
    broken = []
    for target in re.findall(r"\]\((\.\.?/[^)#]+)", body):
        if not (path.parent / target).resolve().exists():
            broken.append(target)
    assert not broken, f"{path}: broken relative links {broken}"


# ------------------------------------------------------------------ catalogue index consistency

CATALOGUE_SKILL = SKILLS_DIR / "dql-antipattern-catalogue" / "SKILL.md"


def _skill_index() -> dict[str, dict]:
    rows = {}
    for m in re.finditer(
        r"^\| `(DQL-\d{3})` \| (.+?) \| (\w+) \| (linter|review)([^|]*)\| ([^|]+)\|$",
        CATALOGUE_SKILL.read_text(encoding="utf-8"),
        re.MULTILINE,
    ):
        rows[m.group(1)] = {
            "title": m.group(2).strip(),
            "severity": m.group(3),
            "detected": m.group(4) == "linter",
            "scope": m.group(6).strip(),
        }
    return rows


def _catalogue() -> dict[str, dict]:
    doc = (ROOT / "docs" / "dql-antipatterns.md").read_text(encoding="utf-8")
    entries = {}
    for m in re.finditer(
        r'### (DQL-\d{3}) [—-] (.+?) <a id="[^"]+"></a>\n\*\*([^*]+)\*\*', doc
    ):
        meta = m.group(3)
        entries[m.group(1)] = {
            "title": m.group(2).strip(),
            "severity": meta.split("·")[0].strip(),
            "detected": "detected" in meta,
        }
    return entries


def test_skill_index_covers_every_catalogued_rule():
    missing = sorted(set(_catalogue()) - set(_skill_index()))
    extra = sorted(set(_skill_index()) - set(_catalogue()))
    assert not missing, f"rules in the catalogue but absent from the skill index: {missing}"
    assert not extra, f"rules in the skill index that do not exist in the catalogue: {extra}"


@pytest.mark.parametrize("rule_id", sorted(_catalogue()))
def test_skill_index_severity_and_detection_match_the_catalogue(rule_id):
    doc, skill = _catalogue()[rule_id], _skill_index()[rule_id]
    assert skill["severity"] == doc["severity"], (
        f"{rule_id}: skill index says {skill['severity']}, catalogue says {doc['severity']}"
    )
    assert skill["detected"] == doc["detected"], (
        f"{rule_id}: skill index and catalogue disagree on whether the linter detects it"
    )


def test_skill_index_scope_matches_rules_yaml():
    rules = {r["id"]: r for r in yaml.safe_load(
        (ROOT / "tools" / "rules.yaml").read_text(encoding="utf-8"))["rules"]}
    for rule_id, row in _skill_index().items():
        if rule_id in rules:
            assert row["scope"] == rules[rule_id].get("scope", "dql"), (
                f"{rule_id}: skill index scope {row['scope']!r} does not match rules.yaml"
            )
        else:
            assert row["scope"] == "—", (
                f"{rule_id}: not in rules.yaml, so the skill index scope should be '—'"
            )
