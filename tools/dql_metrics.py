#!/usr/bin/env python3
"""
dql_metrics.py — deterministic structural metrics for Documentum DQL, and before/after comparison.

The linter answers "which rules fired". This answers "did the rewrite actually make the statement
structurally simpler, and what did that cost in semantics". It needs no repository connection, so it
is the one form of before/after evidence available with no MCP grounding at all.

Every number here is a **count of something present in the statement text**. Nothing is measured,
inferred from a plan, or estimated from data volume — so no output of this tool may ever be reported
as `[MEASURED]` or `[PLAN-DERIVED]`. It is `[HEURISTIC]` evidence by construction, and the value is
that it is reproducible and auditable rather than that it is predictive.

Usage
    python tools/dql_metrics.py --before samples/before/x.dql --after samples/after/x.dql
    python tools/dql_metrics.py samples/before/contract-search.dql     # one side only
    echo "SELECT ..." | python tools/dql_metrics.py --stdin
    python tools/dql_metrics.py --before a.dql --after b.dql --format json
    python tools/dql_metrics.py --explain            # print the complexity formula and exit

Exit codes
    0  success
    2  usage / configuration error
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, asdict, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import dql_lint as L  # noqa: E402

# --------------------------------------------------------------------------------- the formula
#
# Weights are stated here and printable with --explain, because a composite score whose formula is
# not published reads as calibrated when it is not. Each weight is justified by what the construct
# costs in the *generated SQL*, not by intuition:

COMPLEXITY_WEIGHTS: dict[str, tuple[int, str]] = {
    "subquery_depth":        (3, "each level is a separately materialized set, re-entered through "
                                 "the security views"),
    "subqueries":            (1, "base cost of each subquery"),
    "or_predicates":         (1, "one access path per branch, then a de-duplicating union"),
    "correlated_subqueries": (2, "evaluated once per outer row"),
    "any_predicates":        (2, "one _r join each, plus row multiplication and a DISTINCT"),
    "non_sargable":          (2, "defeats any index on the column; forces a scan"),
    "extra_joined_types":    (2, "a join the DQL text does not show"),
    "sort_keys":             (1, "a sort over the intermediate result set"),
    "select_star":           (3, "projects every attribute at every level of the type hierarchy"),
    "unbounded":             (2, "materializes and transfers every matching row"),
    "broad_type":            (3, "spans the repository under the security views"),
}

# Raw score that maps to 10.0.
#
# Calibrated against samples/before/: the worst single statement there scores raw 12, so 12 puts the
# worst known real-world anti-pattern at the top of the scale and anything worse simply caps at 10.
# A ceiling picked for roundness instead (30 was the first attempt) parks every real statement in the
# bottom third, which makes the score look precise while carrying no information.
# tests/test_dql_metrics.py asserts the corpus maximum stays in the 7.0-10.0 band, so this constant
# cannot silently drift out of calibration as the corpus grows.
COMPLEXITY_CEILING = 12

# Which rules, when resolved by a rewrite, imply the result set may have changed. Derived from the
# semantic deltas already documented in docs/dql-antipatterns.md — not a fresh judgement.
#
# Only DETECTED rules belong here: risk is computed from the linter's findings, so a review-judgement
# rule could never appear on either side of the comparison. Anything absent defaults to LOW.
SEMANTIC_RISK: dict[str, str] = {
    "DQL-002": "HIGH",    # substring -> prefix, or RDBMS -> full text: different matching semantics
    "DQL-004": "HIGH",    # i_latest_flag is not a symbolic label, and differs under branching
    "DQL-013": "HIGH",    # NOT IN NULL semantics are not NOT EXISTS semantics
    "DQL-031": "HIGH",    # querying the type includes subtypes the string compare excluded
    "DQL-037": "HIGH",    # ROW_BASED returns one row per repeating-attribute combination
    "DQL-039": "HIGH",    # version scope: one version vs the whole chronicle
    "DQL-040": "HIGH",    # virtual-document binding depends on version labels
    "DQL-005": "MEDIUM",  # type narrowing drops subtypes the caller may have handled
    "DQL-006": "MEDIUM",  # bounding changes which rows are returned
    "DQL-007": "MEDIUM",  # a narrower folder scope drops objects
    "DQL-008": "MEDIUM",  # restructuring repeating-attribute predicates can change duplicates
    "DQL-029": "MEDIUM",
    "DQL-033": "MEDIUM",  # fixing a contradiction necessarily changes an always-empty result set
}
RISK_ORDER = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}
_FILTERING_ORDER = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}

# Low-selectivity system flags. An equality on one of these is not evidence of early filtering.
_WEAK_EQUALITY_ATTRS = {"i_latest_flag", "i_is_deleted", "i_has_folder", "r_object_type"}

_LEADING_WILDCARD = re.compile(r"\blike\s+'%", re.IGNORECASE)
_FUNC_ON_COLUMN = re.compile(
    r"\b(?:upper|lower|substr|ltrim|rtrim|datetostring|datetostring_local|concat)"
    r"\s*\(\s*[a-z_][a-z0-9_]*\s*\)\s*(?:=|<>|!=|\blike\b|\bin\b)",
    re.IGNORECASE,
)
_FROM_TERMINATOR = re.compile(
    r"\b(?:where|order\s+by|group\s+by|having|union|intersect|minus|enable|search\s+document)\b",
    re.IGNORECASE,
)
_ORDER_TERMINATOR = re.compile(
    r"\b(?:enable|union|intersect|minus)\b", re.IGNORECASE
)


# --------------------------------------------------------------------------------------- model


@dataclass
class Metrics:
    statements: int = 0
    subquery_depth: int = 0
    subqueries: int = 0
    or_predicates: int = 0
    correlated_subqueries: int = 0
    any_predicates: int = 0
    joined_types: int = 0
    non_sargable: int = 0
    sort_keys: int = 0
    select_star: int = 0
    projected_attributes: int = 0
    unbounded: int = 0
    broad_type: int = 0
    raw_score: int = 0
    complexity: float = 0.0
    filtering_early: str = "LOW"
    rule_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------------- primitives


def _clause_span(masked: str, keyword: re.Pattern, terminator: re.Pattern) -> tuple[int, int] | None:
    """Span of a top-level clause body, from after `keyword` to the next top-level `terminator`."""
    m = L._depth0_search(masked, keyword)
    if not m:
        return None
    start, depth = m.end(), 0
    for i in range(start, len(masked)):
        c = masked[i]
        if c == "(":
            depth += 1
        elif c == ")":
            if depth == 0:
                return (start, i)
            depth -= 1
        elif depth == 0 and terminator.match(masked, i):
            return (start, i)
    return (start, len(masked))


def _top_level_items(segment: str) -> list[str]:
    """Split a clause body on commas at parenthesis depth 0."""
    items, depth, start = [], 0, 0
    for i, c in enumerate(segment):
        if c == "(":
            depth += 1
        elif c == ")":
            depth = max(0, depth - 1)
        elif c == "," and depth == 0:
            items.append(segment[start:i])
            start = i + 1
    items.append(segment[start:])
    return [s.strip() for s in items if s.strip()]


def _subquery_spans(masked: str) -> list[tuple[int, int]]:
    return [(m.start(), L._match_paren(masked, m.start()))
            for m in re.finditer(r"\(\s*select\b", masked, re.IGNORECASE)]


def _max_nesting_depth(spans: list[tuple[int, int]]) -> int:
    """Deepest subquery nesting. A top-level subquery is depth 1."""
    if not spans:
        return 0
    return max(1 + sum(1 for a, b in spans if a < lo and hi <= b) for lo, hi in spans)


def _is_correlated(body: str) -> bool:
    """A subquery body that equates two differently-qualified columns references the outer query."""
    for m in re.finditer(r"([a-z_][a-z0-9_]*)\.[a-z_][a-z0-9_]*\s*=\s*"
                         r"([a-z_][a-z0-9_]*)\.[a-z_][a-z0-9_]*", body, re.IGNORECASE):
        if m.group(1).lower() != m.group(2).lower():
            return True
    return False


def _has_selective_equality(masked: str, where: str) -> bool:
    """An `=` predicate on something other than a low-selectivity system flag."""
    for m in re.finditer(r"\b([a-z_][a-z0-9_]*)\s*=\s*", where, re.IGNORECASE):
        name = m.group(1).lower()
        if name not in _WEAK_EQUALITY_ATTRS and name not in L._NOT_AN_ATTRIBUTE:
            return True
    return False


# ------------------------------------------------------------------------------------ counting


def statement_metrics(dql: str) -> Metrics:
    """Structural metrics for a single DQL statement."""
    text = L.normalize(dql)
    masked = L.mask_literals(text)

    wspan = L.where_span(masked)
    where = masked[wspan[0]:wspan[1]] if wspan else ""

    subs = _subquery_spans(masked)
    from_span = _clause_span(masked, re.compile(r"\bfrom\b", re.IGNORECASE), _FROM_TERMINATOR)
    order_span = _clause_span(masked, re.compile(r"\border\s+by\b", re.IGNORECASE),
                              _ORDER_TERMINATOR)

    select_span = None
    sel = L._depth0_search(masked, re.compile(r"\bselect\b", re.IGNORECASE))
    if sel and from_span:
        frm = L._depth0_search(masked, re.compile(r"\bfrom\b", re.IGNORECASE), sel.end())
        if frm:
            select_span = (sel.end(), frm.start())

    star, projected = 0, 0
    if select_span:
        for item in _top_level_items(masked[select_span[0]:select_span[1]]):
            bare = re.sub(r"^(?:all|distinct)\s+", "", item, flags=re.IGNORECASE).strip()
            if bare == "*":
                star = 1
        projected = -1 if star else len(_top_level_items(masked[select_span[0]:select_span[1]]))

    m = Metrics(
        statements=1,
        subquery_depth=_max_nesting_depth(subs),
        subqueries=len(subs),
        or_predicates=len(re.findall(r"\bor\b", where, re.IGNORECASE)),
        correlated_subqueries=sum(1 for lo, hi in subs if _is_correlated(masked[lo:hi])),
        any_predicates=len(re.findall(r"\bany\s+[a-z_][a-z0-9_]*", masked, re.IGNORECASE)),
        joined_types=len(_top_level_items(masked[from_span[0]:from_span[1]])) if from_span else 0,
        # The leading-wildcard pattern must see the UNMASKED text: mask_literals() blanks the
        # contents of literals, and the '%' that makes the predicate non-sargable is inside one.
        non_sargable=(len(_LEADING_WILDCARD.findall(text))
                      + len(_FUNC_ON_COLUMN.findall(masked))),
        sort_keys=len(_top_level_items(masked[order_span[0]:order_span[1]])) if order_span else 0,
        select_star=star,
        projected_attributes=projected,
        unbounded=0 if re.search(r"\breturn_top\b", masked, re.IGNORECASE) else 1,
        broad_type=1 if re.search(r"\bfrom\s+(?:dm_sysobject|dm_document)\b", masked,
                                  re.IGNORECASE) else 0,
    )

    m.raw_score = _raw_score(m)
    m.complexity = round(min(10.0, 10.0 * m.raw_score / COMPLEXITY_CEILING), 1)
    m.filtering_early = _filtering_early(m, masked, where)
    return m


def _raw_score(m: Metrics) -> int:
    w = {k: v[0] for k, v in COMPLEXITY_WEIGHTS.items()}
    return (
        w["subquery_depth"] * m.subquery_depth
        + w["subqueries"] * m.subqueries
        + w["or_predicates"] * m.or_predicates
        + w["correlated_subqueries"] * m.correlated_subqueries
        + w["any_predicates"] * m.any_predicates
        + w["non_sargable"] * m.non_sargable
        + w["extra_joined_types"] * max(0, m.joined_types - 1)
        + w["sort_keys"] * m.sort_keys
        + w["select_star"] * m.select_star
        + w["unbounded"] * m.unbounded
        + w["broad_type"] * m.broad_type
    )


def _filtering_early(m: Metrics, masked: str, where: str) -> str:
    """How much work the statement can avoid before materializing rows.

    Four independent conditions, each worth one point: the result set is bounded, the type is not a
    repository-wide one, no predicate is non-sargable, and at least one equality predicate is on
    something more selective than a system flag.
    """
    points = sum((
        m.unbounded == 0,
        m.broad_type == 0,
        m.non_sargable == 0,
        _has_selective_equality(masked, where),
    ))
    return "HIGH" if points >= 4 else "MEDIUM" if points >= 2 else "LOW"


def aggregate(items: list[Metrics]) -> Metrics:
    """Combine per-statement metrics. Counts sum; depth takes the max; complexity takes the mean."""
    if not items:
        return Metrics()
    if len(items) == 1:
        return items[0]
    agg = Metrics(
        statements=len(items),
        subquery_depth=max(i.subquery_depth for i in items),
        subqueries=sum(i.subqueries for i in items),
        or_predicates=sum(i.or_predicates for i in items),
        correlated_subqueries=sum(i.correlated_subqueries for i in items),
        any_predicates=sum(i.any_predicates for i in items),
        joined_types=sum(i.joined_types for i in items),
        non_sargable=sum(i.non_sargable for i in items),
        sort_keys=sum(i.sort_keys for i in items),
        select_star=sum(i.select_star for i in items),
        projected_attributes=-1 if any(i.select_star for i in items)
        else sum(max(0, i.projected_attributes) for i in items),
        unbounded=sum(i.unbounded for i in items),
        broad_type=sum(i.broad_type for i in items),
        # Counts sum, but the score is PER STATEMENT — summing raw across a file would report a
        # 5-statement file as five times as complex as the same query written once, and the raw
        # numerator must stay consistent with the complexity it produces.
        raw_score=round(sum(i.raw_score for i in items) / len(items)),
    )
    agg.complexity = round(sum(i.complexity for i in items) / len(items), 1)
    # Report the weakest statement's rating: a file is only filtering early if all of it does.
    agg.filtering_early = min((i.filtering_early for i in items),
                              key=lambda r: _FILTERING_ORDER[r])
    return agg


# -------------------------------------------------------------------------------------- inputs


def metrics_for_paths(paths: list[Path], rules: list[L.Rule]) -> Metrics:
    """Aggregate metrics across every DQL statement extracted from `paths`."""
    per_statement: list[Metrics] = []
    for path in paths:
        for snip in L.extract(path):
            if snip.scope == "dql":
                per_statement.append(statement_metrics(snip.text))
    agg = aggregate(per_statement)
    agg.rule_ids = sorted({f.rule_id for f in L.lint(paths, rules)})
    return agg


def metrics_for_text(dql: str, rules: list[L.Rule]) -> Metrics:
    m = statement_metrics(dql)
    m.rule_ids = sorted({f.rule_id for f in L.lint_text(dql, rules)})
    return m


def semantic_risk(before: Metrics, after: Metrics) -> tuple[str, list[str], list[str]]:
    """Risk grade for the rewrite, plus which rules it resolved and which it introduced.

    The grade is the highest risk among the rules the rewrite *resolved*, read from SEMANTIC_RISK —
    which is itself a projection of the semantic deltas documented in the catalogue. A rewrite that
    resolves nothing carries no derived risk, which is not the same as being safe.
    """
    resolved = sorted(set(before.rule_ids) - set(after.rule_ids))
    introduced = sorted(set(after.rule_ids) - set(before.rule_ids))
    if not resolved:
        return "NONE", resolved, introduced
    grade = max((SEMANTIC_RISK.get(r, "LOW") for r in resolved), key=lambda g: RISK_ORDER[g])
    return grade, resolved, introduced


# -------------------------------------------------------------------------------------- output

_ROWS: list[tuple[str, str]] = [
    ("Statements", "statements"),
    ("Nested subqueries (max depth)", "subquery_depth"),
    ("Subqueries (total)", "subqueries"),
    ("OR predicates", "or_predicates"),
    ("Correlated subqueries", "correlated_subqueries"),
    ("ANY (repeating-attribute) predicates", "any_predicates"),
    ("Joined types", "joined_types"),
    ("Non-sargable predicates", "non_sargable"),
    ("Sort keys", "sort_keys"),
    ("Projected attributes", "projected_attributes"),
    ("Unbounded statements", "unbounded"),
    ("Broad-type statements", "broad_type"),
]


def _cell(value) -> str:
    return "*" if value == -1 else str(value)


def render_comparison(before: Metrics, after: Metrics) -> str:
    grade, resolved, introduced = semantic_risk(before, after)
    out = ["", f"{'Metric':<40}{'Before':>12}{'After':>12}", "-" * 64]
    for label, attr in _ROWS:
        out.append(f"{label:<40}{_cell(getattr(before, attr)):>12}{_cell(getattr(after, attr)):>12}")
    out.append("-" * 64)
    out.append(f"{'Estimated complexity':<40}"
               f"{f'{before.complexity}/10':>12}{f'{after.complexity}/10':>12}")
    out.append(f"{'  (raw score / ceiling)':<40}"
               f"{f'{before.raw_score}/{COMPLEXITY_CEILING}':>12}"
               f"{f'{after.raw_score}/{COMPLEXITY_CEILING}':>12}")
    out.append(f"{'Potential filtering early':<40}"
               f"{before.filtering_early:>12}{after.filtering_early:>12}")
    out.append(f"{'Semantic risk':<40}{'-':>12}{grade:>12}")
    out.append("")

    if resolved:
        out.append(f"Rules resolved   : {', '.join(resolved)}")
    if introduced:
        out.append(f"Rules INTRODUCED : {', '.join(introduced)}  <-- the rewrite added findings")
    if grade in ("MEDIUM", "HIGH"):
        drivers = [r for r in resolved if SEMANTIC_RISK.get(r, "LOW") == grade]
        out.append(f"Risk {grade} because the rewrite resolved {', '.join(drivers)}, which the "
                   f"catalogue records as carrying a semantic delta.")
        out.append("Verify the result set with dql_result_checksum before shipping.")
    out.append("")
    out.append("All figures are counts of constructs in the statement text: [HEURISTIC] evidence.")
    out.append("No number here is measured. Run --explain to see the complexity formula.")
    return "\n".join(out) + "\n"


def render_single(m: Metrics, label: str) -> str:
    out = ["", f"{label}", "-" * 64]
    for text, attr in _ROWS:
        out.append(f"{text:<40}{_cell(getattr(m, attr)):>12}")
    out.append("-" * 64)
    out.append(f"{'Estimated complexity':<40}{f'{m.complexity}/10':>12}")
    out.append(f"{'  (raw score / ceiling)':<40}{f'{m.raw_score}/{COMPLEXITY_CEILING}':>12}")
    out.append(f"{'Potential filtering early':<40}{m.filtering_early:>12}")
    if m.rule_ids:
        out.append("")
        out.append(f"Rules fired      : {', '.join(m.rule_ids)}")
    out.append("")
    out.append("Counts of constructs in the statement text: [HEURISTIC] evidence, nothing measured.")
    return "\n".join(out) + "\n"


def render_json(before: Metrics, after: Metrics | None) -> str:
    doc: dict = {
        "tool": "dql_metrics",
        "version": "1.0.0",
        "evidence_tag": "HEURISTIC",
        "complexity_ceiling": COMPLEXITY_CEILING,
        "complexity_weights": {k: v[0] for k, v in COMPLEXITY_WEIGHTS.items()},
        "before": before.to_dict(),
    }
    if after is not None:
        grade, resolved, introduced = semantic_risk(before, after)
        doc["after"] = after.to_dict()
        doc["delta"] = {
            "complexity": round(after.complexity - before.complexity, 1),
            "raw_score": after.raw_score - before.raw_score,
            "semantic_risk": grade,
            "rules_resolved": resolved,
            "rules_introduced": introduced,
        }
    return json.dumps(doc, indent=2)


def render_explain() -> str:
    out = ["", "Complexity score = min(10, 10 * raw / ceiling)", "",
           f"ceiling = {COMPLEXITY_CEILING}  (raw score that maps to 10.0; calibrated against "
           f"samples/before/)", "", f"{'Contribution':<24}{'Weight':>7}   Why it costs", "-" * 96]
    for name, (weight, why) in COMPLEXITY_WEIGHTS.items():
        out.append(f"{name:<24}{weight:>7}   {why}")
    out.append("-" * 96)
    out.append("")
    out.append("Filtering-early rating: one point each for bounded, narrow type, all predicates")
    out.append("sargable, and at least one equality on a non-system attribute. 4 = HIGH, 2-3 =")
    out.append("MEDIUM, 0-1 = LOW.")
    out.append("")
    out.append("Semantic risk: the highest risk among the rules the rewrite resolved, read from")
    out.append("SEMANTIC_RISK: a projection of the deltas documented in docs/dql-antipatterns.md.")
    out.append("")
    out.append("The score is a comparison aid for one statement against its own rewrite. It is NOT")
    out.append("a cross-statement cost model and must never be reported as a measurement.")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Structural metrics and before/after comparison for Documentum DQL")
    ap.add_argument("targets", nargs="*", help="files or directories to measure (one side only)")
    ap.add_argument("--before", help="the original statement or file")
    ap.add_argument("--after", help="the rewritten statement or file")
    ap.add_argument("--rules", default=str(L.DEFAULT_RULES), help="path to rules.yaml")
    ap.add_argument("--rdbms", choices=["oracle", "sqlserver", "unknown"], default="unknown")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    ap.add_argument("--out", help="write output to this file instead of stdout")
    ap.add_argument("--stdin", action="store_true", help="measure a single statement from stdin")
    ap.add_argument("--explain", action="store_true",
                    help="print the complexity formula and its justification, then exit")
    args = ap.parse_args(argv)

    if args.explain:
        sys.stdout.write(render_explain())
        return 0

    rules_path = Path(args.rules)
    if not rules_path.exists():
        sys.stderr.write(f"dql_metrics: rules file not found: {rules_path}\n")
        return 2
    rules = L.load_rules(rules_path, args.rdbms)

    if (args.before is None) != (args.after is None):
        sys.stderr.write("dql_metrics: --before and --after must be given together\n")
        return 2

    if args.before:
        before = metrics_for_paths(L.iter_files([args.before]), rules)
        after = metrics_for_paths(L.iter_files([args.after]), rules)
        if not before.statements or not after.statements:
            sys.stderr.write("dql_metrics: no DQL statements found on one or both sides\n")
            return 2
        rendered = (render_comparison(before, after) if args.format == "text"
                    else render_json(before, after))
    elif args.stdin:
        m = metrics_for_text(sys.stdin.read(), rules)
        rendered = render_single(m, "<stdin>") if args.format == "text" else render_json(m, None)
    elif args.targets:
        m = metrics_for_paths(L.iter_files(args.targets), rules)
        if not m.statements:
            sys.stderr.write("dql_metrics: no DQL statements found\n")
            return 2
        rendered = (render_single(m, " ".join(args.targets)) if args.format == "text"
                    else render_json(m, None))
    else:
        ap.print_help()
        return 2

    if args.out:
        Path(args.out).write_text(rendered, encoding="utf-8")
        sys.stderr.write(f"dql_metrics: wrote {args.format} to {args.out}\n")
    else:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    sys.exit(main())
