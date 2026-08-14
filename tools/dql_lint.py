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
from typing import Callable, Iterable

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

# Comment directives that survive normalize(). Rules that ask "did the author justify this?" can only
# answer if the marker reaches the matcher, so these are preserved as a bare marker — the prose is
# always discarded, so an explanation can never itself satisfy or trigger a rule.
#   hint:            DQL-009 — a plan hint carries a rationale and an expiry review date
#   semantic-delta:  DQL-037 — a construct that changes the result-set shape is acknowledged
DIRECTIVE_COMMENTS = ("hint", "semantic-delta")

_DIRECTIVE_ALT = "|".join(DIRECTIVE_COMMENTS)
_DIRECTIVE_COMMENT = re.compile(rf"--[ \t]*({_DIRECTIVE_ALT})\s*:[^\n]*", re.IGNORECASE)
_PLAIN_COMMENT = re.compile(rf"--(?![ \t]*(?:{_DIRECTIVE_ALT})\s*:)[^\n]*", re.IGNORECASE)


# --------------------------------------------------------------------------------------- model


@dataclass
class Hit:
    """An analyzer result. Duck-types the part of re.Match the engine uses, plus a note naming
    the specific structure found, so one rule id can explain which of its shapes fired."""
    offset: int
    note: str = ""

    def start(self) -> int:
        return self.offset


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
    analyzer: Callable[[str], Hit | None] | None = None
    analyzer_name: str = ""

    def matches(self, text: str) -> bool:
        return self.first_match(text) is not None

    def first_match(self, text: str) -> re.Match | Hit | None:
        """Return the match that best anchors this rule, or None if the rule does not fire.

        `none_of` vetoes first, then `all_of` and the analyzer must both succeed, then `any_of`
        needs one hit. An analyzer counts as a detection clause in its own right, so a rule may
        declare only `analyzer:` and no regexes.
        """
        if self.none_of and any(p.search(text) for p in self.none_of):
            return None
        anchor: re.Match | Hit | None = None
        if self.all_of:
            hits = [p.search(text) for p in self.all_of]
            if not all(hits):
                return None
            anchor = hits[0]
        if self.analyzer is not None:
            hit = self.analyzer(text)
            if hit is None:
                return None
            # The analyzer knows *why* the rule fired, so let it own the anchor and the note.
            anchor = hit
        if self.any_of:
            hits = [m for m in (p.search(text) for p in self.any_of) if m]
            if not hits:
                return None
            anchor = anchor or hits[0]
        if not (self.any_of or self.all_of or self.analyzer):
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


# -------------------------------------------------------------------------- semantic analyzers
#
# Four anti-patterns are structural properties of the statement, not textual ones: predicate
# redundancy, subquery nesting depth, OR-chain breadth and EXISTS correlation. No regex over
# whitespace-normalized text can decide them, so a rule may declare `detect.analyzer: <name>`
# and the function registered under that name is consulted instead of, or alongside, its regexes.
#
# These analyzers do a deliberately shallow parse: mask string literals, find the WHERE clause,
# split on AND/OR at parenthesis depth 0. That is enough for the shapes below and it stays
# predictable. Anything it cannot confidently decide it declines to report — a false negative here
# costs a missed annotation, a false positive costs the guild's trust in the whole gate.


_COMPARISON = r"(?:<=|>=|<>|!=|=|<|>|\blike\b)"

# Predicates the shallow parser must not treat as simple attribute comparisons.
_OPAQUE_CONJUNCT = re.compile(
    r"^\s*(?:any\b|not\b|exists\b|folder\s*\(|cabinet\s*\(|search\b|\(|\d)", re.IGNORECASE
)

_SIMPLE_PREDICATE = re.compile(
    rf"^\s*([a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)?)\s*({_COMPARISON})\s*(.+?)\s*$",
    re.IGNORECASE,
)

# Keywords that can appear immediately left of a comparison operator and are not attributes.
_NOT_AN_ATTRIBUTE = {
    "and", "or", "not", "where", "select", "from", "any", "exists", "in", "is", "null",
    "true", "false", "enable", "by", "order", "group", "having", "case", "when", "then", "else",
}

_WHERE_TERMINATOR = re.compile(
    r"\b(?:order\s+by|group\s+by|having|union|intersect|minus|enable)\b", re.IGNORECASE
)


def mask_literals(text: str) -> str:
    """Blank out the contents of single-quoted literals, preserving length and every index.

    Structural scanning must not trip over an AND, an OR or a parenthesis inside a value. Index
    preservation is the point: callers slice the *original* text using offsets found in the mask.
    """
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        if text[i] != "'":
            i += 1
            continue
        j = i + 1
        while j < n:
            if text[j] == "'":
                if j + 1 < n and text[j + 1] == "'":   # '' is an escaped quote, not a terminator
                    out[j] = out[j + 1] = "x"
                    j += 2
                    continue
                break
            out[j] = "x"
            j += 1
        i = j + 1
    return "".join(out)


def _match_paren(masked: str, open_idx: int) -> int:
    """Index of the ')' closing the '(' at open_idx, or len(masked) if it is unbalanced."""
    depth = 0
    for i in range(open_idx, len(masked)):
        if masked[i] == "(":
            depth += 1
        elif masked[i] == ")":
            depth -= 1
            if depth == 0:
                return i
    return len(masked)


def _depth0_search(masked: str, pattern: re.Pattern, start: int = 0) -> re.Match | None:
    """First match of `pattern` at parenthesis depth 0 at or after `start`."""
    depth = 0
    for i in range(start, len(masked)):
        c = masked[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            m = pattern.match(masked, i)
            if m:
                return m
    return None


def _split_depth0(masked: str, keyword: str) -> list[tuple[int, int]]:
    """Spans between occurrences of `keyword` at parenthesis depth 0. Always at least one span."""
    pat = re.compile(rf"\b{keyword}\b", re.IGNORECASE)
    spans: list[tuple[int, int]] = []
    depth, start, i = 0, 0, 0
    while i < len(masked):
        c = masked[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            m = pat.match(masked, i)
            if m:
                spans.append((start, i))
                start = i = m.end()
                continue
        i += 1
    spans.append((start, len(masked)))
    return spans


def _paren_bodies(masked: str) -> list[tuple[int, int]]:
    """Spans of the top-level parenthesised bodies in `masked`, excluding the parentheses."""
    bodies: list[tuple[int, int]] = []
    i = 0
    while i < len(masked):
        if masked[i] == "(":
            close = _match_paren(masked, i)
            bodies.append((i + 1, close))
            i = close + 1
        else:
            i += 1
    return bodies


def where_span(masked: str) -> tuple[int, int] | None:
    """Span of the outermost WHERE clause body, or None. Ends at ORDER BY / ENABLE / UNION."""
    w = _depth0_search(masked, re.compile(r"\bwhere\b", re.IGNORECASE))
    if not w:
        return None
    start = w.end()
    depth = 0
    for i in range(start, len(masked)):
        c = masked[i]
        if c == "(":
            depth += 1
        elif c == ")":
            if depth == 0:
                return (start, i)
            depth -= 1
        elif depth == 0 and _WHERE_TERMINATOR.match(masked, i):
            return (start, i)
    return (start, len(masked))


def _attributes_in(fragment: str) -> set[str]:
    """Attribute names that appear on the left of a comparison operator in `fragment`."""
    found = set()
    for m in re.finditer(rf"([a-z_][a-z0-9_]*)\s*(?:{_COMPARISON}|\bin\b)", fragment, re.IGNORECASE):
        name = m.group(1).lower()
        if name not in _NOT_AN_ATTRIBUTE:
            found.add(name)
    return found


def _scalar(value: str) -> float | None:
    """Order-comparable form of a literal, or None when it cannot be compared with confidence.

    Only plain numbers and DATE() literals in the documented Documentum format are converted.
    Everything else — bind parameters, DATE('now'), function calls, strings — returns None, and
    the caller then declines to claim a contradiction it cannot prove.
    """
    v = value.strip()
    if re.fullmatch(r"-?\d+(?:\.\d+)?", v):
        return float(v)
    m = re.fullmatch(r"date\s*\(\s*'([^']*)'\s*(?:,\s*'[^']*'\s*)?\)", v, re.IGNORECASE)
    if not m:
        return None
    d = re.fullmatch(
        r"\s*(\d{1,2})/(\d{1,2})/(\d{4})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?\s*", m.group(1)
    )
    if not d:
        return None
    mo, day, yr = int(d.group(1)), int(d.group(2)), int(d.group(3))
    hh, mi, ss = (int(d.group(i)) if d.group(i) else 0 for i in (4, 5, 6))
    # Positional encoding — monotonic because every field is below its multiplier.
    return yr * 10**10 + mo * 10**8 + day * 10**6 + hh * 10**4 + mi * 10**2 + ss


def _like_prefix(value: str) -> str | None:
    """The literal prefix of a LIKE pattern, or None if it starts with a wildcard."""
    m = re.fullmatch(r"'(.*)'", value.strip(), re.DOTALL)
    if not m or m.group(1).startswith(("%", "_")):
        return None
    return re.split(r"[%_]", m.group(1))[0]


def analyze_redundant_predicates(text: str) -> Hit | None:
    """DQL-033 — duplicated, subsumed or contradictory predicates in a conjunctive WHERE.

    Only pure AND-chains are examined. A top-level OR makes the clause a disjunction, where none
    of these inferences hold, so the analyzer declines rather than guesses.
    """
    masked = mask_literals(text)
    span = where_span(masked)
    if not span:
        return None
    lo, hi = span
    clause = masked[lo:hi]
    if len(_split_depth0(clause, "or")) > 1:
        return None

    # (attr) -> [(op, value, absolute offset)]
    predicates: dict[str, list[tuple[str, str, int]]] = {}
    for s, e in _split_depth0(clause, "and"):
        conjunct = clause[s:e]
        if _OPAQUE_CONJUNCT.match(conjunct):
            continue
        m = _SIMPLE_PREDICATE.match(conjunct)
        if not m:
            continue
        attr = m.group(1).lower().split(".")[-1]
        op = m.group(2).lower()
        # Slice the value out of the ORIGINAL text: the mask has blanked the literal contents.
        v_lo = lo + s + m.start(3)
        value = " ".join(text[v_lo:lo + s + m.end(3)].split())
        predicates.setdefault(attr, []).append((op, value, lo + s))

    lower_ops, upper_ops = {">", ">="}, {"<", "<="}
    for attr, preds in predicates.items():
        if len(preds) < 2:
            continue
        for i, (op_a, val_a, _) in enumerate(preds):
            for op_b, val_b, off_b in preds[i + 1:]:
                if op_a == op_b and val_a == val_b:
                    return Hit(off_b, f"{attr} {op_a} {val_a} is stated twice")
                if op_a == "=" and op_b == "=" and val_a != val_b:
                    return Hit(off_b, f"{attr} cannot equal both {val_a} and {val_b}; "
                                      f"the result set is always empty")
                if op_a in lower_ops and op_b in lower_ops:
                    return Hit(off_b, f"two lower bounds on {attr}; the looser one is redundant")
                if op_a in upper_ops and op_b in upper_ops:
                    return Hit(off_b, f"two upper bounds on {attr}; the looser one is redundant")
                if op_a in lower_ops and op_b in upper_ops or op_a in upper_ops and op_b in lower_ops:
                    low = val_a if op_a in lower_ops else val_b
                    high = val_b if op_a in lower_ops else val_a
                    lo_s, hi_s = _scalar(low), _scalar(high)
                    if lo_s is not None and hi_s is not None and lo_s >= hi_s:
                        return Hit(off_b, f"{attr} range {low}..{high} is empty")
                if op_a == "like" and op_b == "like":
                    pa, pb = _like_prefix(val_a), _like_prefix(val_b)
                    if pa is not None and pb is not None and pa != pb:
                        if pa.startswith(pb) or pb.startswith(pa):
                            return Hit(off_b, f"{attr} LIKE {val_a} and {val_b}: "
                                              f"one pattern subsumes the other")
                        return Hit(off_b, f"{attr} LIKE {val_a} and {val_b} cannot both hold")
    return None


def analyze_in_subquery_depth(text: str) -> Hit | None:
    """DQL-034 — an IN (SELECT ...) nested inside another IN (SELECT ...)."""
    masked = mask_literals(text)
    pat = re.compile(r"\b(?:not\s+)?in\s*(\()\s*select\b", re.IGNORECASE)
    spans = [(m.start(1), _match_paren(masked, m.start(1))) for m in pat.finditer(masked)]
    for outer_lo, outer_hi in spans:
        for inner_lo, _ in spans:
            if outer_lo < inner_lo < outer_hi:
                return Hit(inner_lo, "IN (SELECT ...) nested inside another IN (SELECT ...)")
    return None


def analyze_or_chain(text: str) -> Hit | None:
    """DQL-015 — an OR group whose branches span more than one attribute."""
    masked = mask_literals(text)
    span = where_span(masked)
    if not span:
        return None
    lo, hi = span

    groups: list[tuple[int, list[set[str]]]] = []

    def collect(seg_lo: int, seg_hi: int) -> None:
        seg = masked[seg_lo:seg_hi]
        branches = _split_depth0(seg, "or")
        if len(branches) > 1:
            groups.append((seg_lo, [_attributes_in(seg[s:e]) for s, e in branches]))
        for s, e in branches:
            for b_lo, b_hi in _paren_bodies(seg[s:e]):
                collect(seg_lo + s + b_lo, seg_lo + s + b_hi)

    collect(lo, hi)
    for offset, branches in groups:
        attrs = set().union(*branches) if branches else set()
        if len(attrs) > 1:
            return Hit(offset, "OR spans " + ", ".join(sorted(attrs)))
    return None


def analyze_exists_correlation(text: str) -> Hit | None:
    """DQL-035 — EXISTS with no correlation, or correlated on something other than r_object_id."""
    masked = mask_literals(text)
    for m in re.finditer(r"\b(?:not\s+)?exists\s*(\()\s*select\b", masked, re.IGNORECASE):
        open_idx = m.start(1)
        body = masked[open_idx + 1:_match_paren(masked, open_idx)]
        correlations = [
            (c.group(1).lower(), c.group(2).lower(), c.group(3).lower(), c.group(4).lower())
            for c in re.finditer(
                r"([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*)\s*=\s*"
                r"([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*)",
                body, re.IGNORECASE,
            )
        ]
        cross = [c for c in correlations if c[0] != c[2]]
        if not cross:
            return Hit(m.start(), "the EXISTS subquery is uncorrelated: it does not reference "
                                  "the outer query, so it evaluates to one constant answer")
        if not any("r_object_id" in (c[1], c[3]) for c in cross):
            joined = ", ".join(f"{a}.{b} = {c}.{d}" for a, b, c, d in cross)
            return Hit(m.start(), f"correlated on {joined} rather than on r_object_id")
    return None


def analyze_subquery_in_projection(text: str) -> Hit | None:
    """DQL-032 — a subquery in the SELECT list, which executes once per returned row."""
    masked = mask_literals(text)
    sel = _depth0_search(masked, re.compile(r"\bselect\b", re.IGNORECASE))
    if not sel:
        return None
    frm = _depth0_search(masked, re.compile(r"\bfrom\b", re.IGNORECASE), sel.end())
    if not frm:
        return None
    projection = masked[sel.end():frm.start()]
    inner = re.search(r"\bselect\b", projection, re.IGNORECASE)
    if not inner:
        return None
    return Hit(sel.end() + inner.start(), "subquery in the SELECT list")


ANALYZERS: dict[str, Callable[[str], Hit | None]] = {
    "redundant_predicates": analyze_redundant_predicates,
    "in_subquery_depth": analyze_in_subquery_depth,
    "or_chain": analyze_or_chain,
    "exists_correlation": analyze_exists_correlation,
    "subquery_in_projection": analyze_subquery_in_projection,
}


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
        analyzer_name = det.get("analyzer", "") or ""
        if analyzer_name and analyzer_name not in ANALYZERS:
            raise ValueError(
                f"{raw['id']}: unknown analyzer {analyzer_name!r}; "
                f"known analyzers are {', '.join(sorted(ANALYZERS))}"
            )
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
                analyzer=ANALYZERS.get(analyzer_name),
                analyzer_name=analyzer_name,
            )
        )
    return rules


# ---------------------------------------------------------------------------------- extraction


def normalize(text: str) -> str:
    """Collapse whitespace and strip DQL comments so regexes see a stable shape.

    Directive comments survive (see DIRECTIVE_COMMENTS). A rule can only ask "did the author justify
    this?" if the marker reaches the matcher — stripping every comment first made DQL-009 fire on
    correctly justified hints, which is the opposite of its intent.

    Only the marker survives, never the prose. A reviewer's explanation must not be able to satisfy
    or trigger a rule: "-- hint: avoids a SELECT * over dm_sysobject" should not read as a finding.
    """
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)
    text = _DIRECTIVE_COMMENT.sub(lambda m: f" -- {m.group(1).lower()}: ", text)
    text = _PLAIN_COMMENT.sub(" ", text)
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


def _with_note(rationale: str, match: re.Match | Hit | None) -> str:
    """Append an analyzer's note to the rule's rationale.

    The rule explains the class of problem; the note says which instance was found. Keeping it in
    the rationale rather than a new field leaves the JSON and SARIF schemas unchanged.
    """
    note = getattr(match, "note", "") or ""
    return f"{rationale} Found here: {note}." if note else rationale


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
                        rationale=_with_note(rule.rationale, m),
                        remediation=rule.remediation,
                        doc_anchor=rule.doc_anchor,
                    )
                )
    findings.sort(key=lambda f: (-SEVERITY_ORDER[f.severity], f.path, f.line, f.rule_id))
    return findings


def lint_text(text: str, rules: list[Rule], label: str = "<stdin>") -> list[Finding]:
    snip = Snippet(label, 1, "dql", normalize(text), text.strip())
    findings: list[Finding] = []
    for r in rules:
        if r.scope != "dql":
            continue
        m = r.first_match(snip.text)
        if m is None:
            continue
        findings.append(
            Finding(r.id, r.severity, r.title, label, 1, snip.raw[:300],
                    _with_note(r.rationale, m), r.remediation, r.doc_anchor)
        )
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
            "properties": {
                "tags": ["documentum", "dql", "performance"]
                        + (["structural"] if r.analyzer_name else []),
                "severity": r.severity,
                # Which mechanism decided this rule, so a reviewer can tell a textual match from a
                # structural one when judging how much to trust a finding.
                "detection": r.analyzer_name or "regex",
            },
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
