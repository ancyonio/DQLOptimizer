#!/usr/bin/env python3
"""
dql_lint.py — deterministic Documentum DQL anti-pattern linter.

The deterministic half of the DQL Copilot Optimizer. Detection and CI gating are done here so
they are reproducible and auditable; rewriting and judgement are left to the agent.

Extracts DQL from .dql/.sql files, Java string literals and concatenations, and XML/JSON/properties
configuration values, then applies the rule catalogue in tools/rules.yaml.

Usage
    python tools/dql_lint.py src/                       # human-readable
    python tools/dql_lint.py --format json src/         # for agents
    python tools/dql_lint.py --format sarif --out results.sarif src/
    python tools/dql_lint.py --changed-only --base origin/main --format sarif --out r.sarif
    echo "SELECT * FROM dm_document" | python tools/dql_lint.py --stdin
    python tools/dql_lint.py --fail-on blocker src/     # CI gate
    python tools/dql_lint.py --exclude 'samples/before/**' .   # skip fixture corpora

Suppression
    -- dql-lint:disable=DQL-006 reason="preview list is inherently bounded upstream"
    // dql-lint:disable=DQL-022 reason="ids are always <10, batching adds no value"
    A reason is mandatory; suppressions without one are reported as violations of DQL-000.

Exit codes
    0  no findings at or above --fail-on
    1  findings at or above --fail-on
    2  usage / configuration error
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field, asdict
from pathlib import Path, PurePath
from typing import Iterable

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.stderr.write("dql_lint: PyYAML is required (pip install pyyaml)\n")
    sys.exit(2)

SEVERITY_ORDER = {"info": 0, "minor": 1, "major": 2, "blocker": 3}
SARIF_LEVEL = {"info": "note", "minor": "note", "major": "warning", "blocker": "error"}

DEFAULT_RULES = Path(__file__).with_name("rules.yaml")

DQL_FILE_EXT = {".dql"}
SQL_FILE_EXT = {".sql"}
JAVA_FILE_EXT = {".java"}
CONFIG_FILE_EXT = {".xml", ".json", ".properties", ".yaml", ".yml"}

SKIP_DIRS = {".git", "node_modules", "target", "build", "dist", "__pycache__", ".venv", "venv"}

# A candidate string is treated as DQL if it looks like a SELECT ... FROM statement.
DQL_SHAPE = re.compile(r"\bselect\b.{0,4000}?\bfrom\b", re.IGNORECASE | re.DOTALL)

SUPPRESS = re.compile(
    r"""(?:--|//|\#|<!--)\s*dql-lint:disable\s*=\s*(?P<ids>[A-Za-z0-9\-,\s]+?)
        (?:\s+reason\s*=\s*"(?P<reason>[^"]*)")?\s*(?:-->)?\s*$""",
    re.IGNORECASE | re.VERBOSE,
)


# --------------------------------------------------------------------------------------- model


@dataclass
class Rule:
    id: str
    title: str
    severity: str
    scope: str
    applies_to: str
    rationale: str
    remediation: str
    doc_anchor: str
    any_of: list[re.Pattern] = field(default_factory=list)
    all_of: list[re.Pattern] = field(default_factory=list)
    none_of: list[re.Pattern] = field(default_factory=list)

    def matches(self, text: str) -> bool:
        return self.first_match(text) is not None

    def first_match(self, text: str) -> re.Match | None:
        """Return the match that best anchors this rule, or None if the rule does not fire."""
        if self.none_of and any(p.search(text) for p in self.none_of):
            return None
        anchor: re.Match | None = None
        if self.all_of:
            hits = [p.search(text) for p in self.all_of]
            if not all(hits):
                return None
            anchor = hits[0]
        if self.any_of:
            hits = [m for m in (p.search(text) for p in self.any_of) if m]
            if not hits:
                return None
            anchor = anchor or hits[0]
        if not (self.any_of or self.all_of):
            return None
        return anchor


@dataclass
class Snippet:
    """A chunk of text to lint: either an extracted DQL statement or a code region."""
    path: str
    line: int
    scope: str          # dql | java | config
    text: str           # normalized text used for matching
    raw: str            # original text, for reporting


@dataclass
class Finding:
    rule_id: str
    severity: str
    title: str
    path: str
    line: int
    snippet: str
    rationale: str
    remediation: str
    doc_anchor: str

    def to_dict(self) -> dict:
        return asdict(self)


# ------------------------------------------------------------------------------------- loading


def load_rules(path: Path, rdbms: str) -> list[Rule]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    flags = re.IGNORECASE
    rules: list[Rule] = []
    for raw in data.get("rules", []):
        applies = raw.get("applies_to", "all")
        if applies != "all" and rdbms not in ("unknown", applies):
            continue
        det = raw.get("detect", {}) or {}
        rules.append(
            Rule(
                id=raw["id"],
                title=raw["title"],
                severity=raw.get("severity", "minor"),
                scope=raw.get("scope", "dql"),
                applies_to=applies,
                rationale=" ".join((raw.get("rationale") or "").split()),
                remediation=" ".join((raw.get("remediation") or "").split()),
                doc_anchor=raw.get("doc_anchor", raw["id"].lower()),
                any_of=[re.compile(p, flags) for p in det.get("any_of", [])],
                all_of=[re.compile(p, flags) for p in det.get("all_of", [])],
                none_of=[re.compile(p, flags) for p in det.get("none_of", [])],
            )
        )
    return rules


# ---------------------------------------------------------------------------------- extraction


def normalize(text: str) -> str:
    """Collapse whitespace and strip DQL comments so regexes see a stable shape."""
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)
    text = re.sub(r"--[^\n]*", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _line_of(content: str, index: int) -> int:
    return content.count("\n", 0, index) + 1


def extract_from_dql_file(path: Path, content: str) -> list[Snippet]:
    snippets: list[Snippet] = []
    # Split on ';' or on blank-line-separated blocks, whichever the file uses.
    pos = 0
    for chunk in re.split(r";\s*\n|\n\s*\n", content):
        idx = content.find(chunk, pos)
        pos = idx + len(chunk) if idx >= 0 else pos
        norm = normalize(chunk)
        if DQL_SHAPE.search(norm):
            # Anchor the finding at the SELECT keyword, not at the leading comment block.
            sel = re.search(r"(?im)^\s*select\b", chunk)
            start = max(idx, 0) + (sel.start() if sel else 0)
            snippets.append(
                Snippet(str(path), _line_of(content, start), "dql", norm,
                        (chunk[sel.start():] if sel else chunk).strip())
            )
    return snippets


def _join_concatenation(java_src: str) -> str:
    """Fold `"a" + "b"` and `"a" + var + "b"` into a single literal-ish string."""
    folded = re.sub(r'"\s*\+\s*"', "", java_src)
    folded = re.sub(r'"\s*\+\s*[A-Za-z_][\w.\(\)\[\]]*\s*\+\s*"', " :param ", folded)
    folded = re.sub(r'"\s*\+\s*[A-Za-z_][\w.\(\)\[\]]*', '"', folded)
    return folded


def extract_from_java(path: Path, content: str) -> list[Snippet]:
    snippets: list[Snippet] = []
    folded = _join_concatenation(content)

    # 1) DQL inside string literals
    for m in re.finditer(r'"((?:[^"\\]|\\.){10,4000})"', folded):
        literal = m.group(1)
        norm = normalize(literal)
        if DQL_SHAPE.search(norm):
            # map back to an approximate line in the original file
            anchor = literal[:40].split(" :param")[0]
            idx = content.find(anchor.strip()) if anchor.strip() else -1
            line = _line_of(content, idx) if idx >= 0 else _line_of(folded, m.start())
            snippets.append(Snippet(str(path), line, "dql", norm, literal.strip()))

    # 2) The whole file as a java-scope snippet, for client-side rules
    snippets.append(Snippet(str(path), 1, "java", content, ""))
    return snippets


def extract_from_config(path: Path, content: str) -> list[Snippet]:
    snippets: list[Snippet] = []
    patterns = [
        r">([^<>]{10,4000})<",                      # XML element text
        r'="([^"]{10,4000})"',                      # XML attribute / properties
        r':\s*"((?:[^"\\]|\\.){10,4000})"',         # JSON value
        r"^\s*[\w.]+\s*=\s*(.{10,4000})$",          # .properties
    ]
    for pat in patterns:
        for m in re.finditer(pat, content, re.MULTILINE):
            norm = normalize(m.group(1))
            if DQL_SHAPE.search(norm):
                snippets.append(
                    Snippet(str(path), _line_of(content, m.start()), "dql", norm, m.group(1).strip())
                )
    return snippets


def extract(path: Path) -> list[Snippet]:
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    ext = path.suffix.lower()
    if ext in DQL_FILE_EXT or ext in SQL_FILE_EXT:
        return extract_from_dql_file(path, content)
    if ext in JAVA_FILE_EXT:
        return extract_from_java(path, content)
    if ext in CONFIG_FILE_EXT:
        return extract_from_config(path, content)
    return []


# ---------------------------------------------------------------------------------- suppression


def collect_suppressions(path: Path) -> tuple[dict[int, set[str]], list[Finding]]:
    """Return {line: {rule_ids}} and findings for suppressions missing a reason."""
    suppressed: dict[int, set[str]] = {}
    problems: list[Finding] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return suppressed, problems
    for i, line in enumerate(lines, start=1):
        m = SUPPRESS.search(line)
        if not m:
            continue
        ids = {x.strip().upper() for x in m.group("ids").split(",") if x.strip()}
        # a suppression comment applies to its own line and the next 3 lines
        for offset in range(0, 4):
            suppressed.setdefault(i + offset, set()).update(ids)
        if not (m.group("reason") or "").strip():
            problems.append(
                Finding(
                    rule_id="DQL-000",
                    severity="major",
                    title="Suppression without a reason",
                    path=str(path),
                    line=i,
                    snippet=line.strip(),
                    rationale="Unexplained suppressions accumulate silently and hide real defects.",
                    remediation='Add reason="..." to the dql-lint:disable comment.',
                    doc_anchor="dql-000",
                )
            )
    return suppressed, problems


# --------------------------------------------------------------------------------------- files


def is_excluded(path: Path, patterns: Iterable[str]) -> bool:
    """Match a path against glob patterns. A directory pattern excludes everything under it.

    Patterns are matched against the forward-slash form of the path, so the same pattern works
    on Windows and CI. 'samples/before', 'samples/before/*' and 'samples/before/**' are equivalent.
    """
    candidates = {PurePath(path).as_posix()}
    # A relative pattern must match whether the target was given as a relative or absolute path.
    try:
        candidates.add(Path(path).resolve().relative_to(Path.cwd()).as_posix())
    except (ValueError, OSError):
        pass
    candidates = {c[2:] if c.startswith("./") else c for c in candidates}
    for raw in patterns:
        pat = raw.strip().replace("\\", "/").rstrip("/")
        if pat.startswith("./"):
            pat = pat[2:]
        if not pat:
            continue
        # fnmatch's '*' spans '/', so '<dir>/*' already covers arbitrary depth.
        if any(fnmatch.fnmatch(c, pat) or fnmatch.fnmatch(c, f"{pat}/*") for c in candidates):
            return True
    return False


def iter_files(targets: Iterable[str], exclude: Iterable[str] = ()) -> list[Path]:
    out: list[Path] = []
    exts = DQL_FILE_EXT | SQL_FILE_EXT | JAVA_FILE_EXT | CONFIG_FILE_EXT
    exclude = list(exclude)
    for target in targets:
        p = Path(target)
        if p.is_file():
            out.append(p)
        elif p.is_dir():
            for root, dirs, files in os.walk(p):
                dirs[:] = [d for d in dirs
                           if d not in SKIP_DIRS and not is_excluded(Path(root) / d, exclude)]
                for f in files:
                    fp = Path(root) / f
                    if fp.suffix.lower() in exts:
                        out.append(fp)
    return sorted({p for p in out if not is_excluded(p, exclude)})


def changed_files(base: str) -> list[str] | None:
    """Files changed against `base`, or None if the diff could not be computed.

    An empty list means 'nothing changed' and must stay distinct from None ('cannot tell') —
    conflating the two makes --changed-only silently escalate into a full-repository scan.
    """
    try:
        out = subprocess.run(
            ["git", "diff", "--name-only", "--diff-filter=ACMR", f"{base}...HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        sys.stderr.write(f"dql_lint: cannot diff against {base}; falling back to full scan\n")
        return None
    return [line for line in out.splitlines() if line.strip() and Path(line).exists()]


# --------------------------------------------------------------------------------------- lint


def lint(paths: list[Path], rules: list[Rule]) -> list[Finding]:
    findings: list[Finding] = []
    for path in paths:
        suppressed, suppression_problems = collect_suppressions(path)
        findings.extend(suppression_problems)
        for snip in extract(path):
            for rule in rules:
                if rule.scope != snip.scope:
                    continue
                m = rule.first_match(snip.text)
                if m is None:
                    continue
                # For whole-file (java) snippets, anchor the finding at the match, not line 1.
                if snip.scope == "java":
                    line = _line_of(snip.text, m.start())
                    snippet = " ".join(snip.text[m.start():m.start() + 160].split())
                else:
                    line, snippet = snip.line, (snip.raw or snip.text)[:300]
                if rule.id in suppressed.get(line, set()):
                    continue
                findings.append(
                    Finding(
                        rule_id=rule.id,
                        severity=rule.severity,
                        title=rule.title,
                        path=snip.path,
                        line=line,
                        snippet=snippet,
                        rationale=rule.rationale,
                        remediation=rule.remediation,
                        doc_anchor=rule.doc_anchor,
                    )
                )
    findings.sort(key=lambda f: (-SEVERITY_ORDER[f.severity], f.path, f.line, f.rule_id))
    return findings


def lint_text(text: str, rules: list[Rule], label: str = "<stdin>") -> list[Finding]:
    snip = Snippet(label, 1, "dql", normalize(text), text.strip())
    findings = [
        Finding(r.id, r.severity, r.title, label, 1, snip.raw[:300], r.rationale, r.remediation, r.doc_anchor)
        for r in rules
        if r.scope == "dql" and r.matches(snip.text)
    ]
    findings.sort(key=lambda f: (-SEVERITY_ORDER[f.severity], f.rule_id))
    return findings


# -------------------------------------------------------------------------------------- output


def render_text(findings: list[Finding]) -> str:
    if not findings:
        return "dql_lint: no findings.\n"
    icon = {"blocker": "BLOCKER", "major": "MAJOR  ", "minor": "MINOR  ", "info": "INFO   "}
    lines = []
    for f in findings:
        lines.append(f"{icon[f.severity]}  {f.rule_id}  {f.path}:{f.line}")
        lines.append(f"           {f.title}")
        if f.snippet:
            lines.append(f"           > {f.snippet[:160]}")
        lines.append(f"           why: {f.rationale}")
        lines.append(f"           fix: {f.remediation}")
        lines.append("")
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1
    summary = ", ".join(f"{counts[s]} {s}" for s in ("blocker", "major", "minor", "info") if s in counts)
    lines.append(f"dql_lint: {len(findings)} finding(s) — {summary}")
    return "\n".join(lines) + "\n"


def render_json(findings: list[Finding]) -> str:
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1
    return json.dumps(
        {"tool": "dql_lint", "version": "1.0.0", "counts": counts,
         "findings": [f.to_dict() for f in findings]},
        indent=2,
    )


def render_sarif(findings: list[Finding], rules: list[Rule]) -> str:
    used = {f.rule_id for f in findings}
    sarif_rules = [
        {
            "id": r.id,
            "name": r.id.replace("-", ""),
            "shortDescription": {"text": r.title},
            "fullDescription": {"text": r.rationale},
            "help": {"text": f"{r.rationale}\n\nFix: {r.remediation}"},
            "defaultConfiguration": {"level": SARIF_LEVEL[r.severity]},
            "properties": {"tags": ["documentum", "dql", "performance"], "severity": r.severity},
        }
        for r in rules if r.id in used
    ]
    return json.dumps(
        {
            "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "version": "2.1.0",
            "runs": [{
                "tool": {"driver": {
                    "name": "dql_lint",
                    "informationUri": "https://github.com/your-org/dql-copilot-optimizer",
                    "version": "1.0.0",
                    "rules": sarif_rules,
                }},
                "results": [{
                    "ruleId": f.rule_id,
                    "level": SARIF_LEVEL[f.severity],
                    "message": {"text": f"{f.title} — {f.remediation}"},
                    "locations": [{"physicalLocation": {
                        "artifactLocation": {"uri": f.path},
                        "region": {"startLine": max(f.line, 1)},
                    }}],
                } for f in findings],
            }],
        },
        indent=2,
    )


# ---------------------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Documentum DQL anti-pattern linter")
    ap.add_argument("targets", nargs="*", default=["."], help="files or directories to lint")
    ap.add_argument("--rules", default=str(DEFAULT_RULES), help="path to rules.yaml")
    ap.add_argument("--format", choices=["text", "json", "sarif"], default="text")
    ap.add_argument("--out", help="write output to this file instead of stdout")
    ap.add_argument("--fail-on", choices=["blocker", "major", "minor", "info", "never"],
                    default="never", help="exit 1 when a finding at or above this severity exists")
    ap.add_argument("--rdbms", choices=["oracle", "sqlserver", "unknown"], default="unknown",
                    help="gate vendor-specific rules")
    ap.add_argument("--changed-only", action="store_true", help="lint only files changed vs --base")
    ap.add_argument("--base", default="origin/main", help="base ref for --changed-only")
    ap.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                    help="skip paths matching this glob; repeatable "
                         "(e.g. --exclude 'samples/before/**' for anti-pattern fixtures)")
    ap.add_argument("--stdin", action="store_true", help="lint a single DQL statement from stdin")
    args = ap.parse_args(argv)

    rules_path = Path(args.rules)
    if not rules_path.exists():
        sys.stderr.write(f"dql_lint: rules file not found: {rules_path}\n")
        return 2
    rules = load_rules(rules_path, args.rdbms)

    if args.stdin:
        findings = lint_text(sys.stdin.read(), rules)
    else:
        changed = changed_files(args.base) if args.changed_only else None
        # changed == [] means nothing changed, so lint nothing. Only a failed diff (None)
        # falls back to a full scan.
        if args.changed_only and changed is not None:
            paths = iter_files(changed, args.exclude)
            if not paths:
                sys.stderr.write(f"dql_lint: no lintable files changed vs {args.base}\n")
        else:
            paths = iter_files(args.targets or ["."], args.exclude)
        findings = lint(paths, rules)

    rendered = {
        "text": lambda: render_text(findings),
        "json": lambda: render_json(findings),
        "sarif": lambda: render_sarif(findings, rules),
    }[args.format]()

    if args.out:
        Path(args.out).write_text(rendered, encoding="utf-8")
        sys.stderr.write(f"dql_lint: wrote {args.format} to {args.out} ({len(findings)} findings)\n")
    else:
        sys.stdout.write(rendered)

    if args.fail_on != "never":
        threshold = SEVERITY_ORDER[args.fail_on]
        if any(SEVERITY_ORDER[f.severity] >= threshold for f in findings):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
