"""
Regression tests for dql_metrics.py.

Three things are checked:

  1. **Counting is correct.** Each metric is asserted against a statement whose structure is known
     by construction.
  2. **The score stays calibrated.** A complexity ceiling picked once and never re-checked drifts
     into meaninglessness as the corpus grows. These tests fail when it does.
  3. **The score is directionally honest.** Every optimized sample must score no worse than its
     anti-pattern original — if a rewrite the guild approved scores *higher*, the formula is wrong,
     not the rewrite.

Run:  python -m pytest tests/ -q
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import dql_lint  # noqa: E402
import dql_metrics as M  # noqa: E402

RULES = dql_lint.load_rules(ROOT / "tools" / "rules.yaml", "unknown")
BOUNDED = " ENABLE (RETURN_TOP 10, OPTIMIZE_TOP 10)"


def _statements(directory: str) -> list[tuple[str, int, M.Metrics]]:
    out = []
    for path in dql_lint.iter_files([str(ROOT / "samples" / directory)]):
        for snip in dql_lint.extract(path):
            if snip.scope == "dql":
                out.append((path.name, snip.line, M.statement_metrics(snip.text)))
    return out


# ---------------------------------------------------------------------------------- counting

def test_counts_subquery_nesting_depth():
    flat = M.statement_metrics(
        "SELECT r_object_id FROM my_contract WHERE r_object_id IN (SELECT a FROM b WHERE c = 1)")
    assert (flat.subqueries, flat.subquery_depth) == (1, 1)

    nested = M.statement_metrics(
        "SELECT r_object_id FROM my_contract WHERE r_object_id IN "
        "(SELECT a FROM b WHERE c IN (SELECT d FROM e WHERE f = 1))")
    assert (nested.subqueries, nested.subquery_depth) == (2, 2)

    siblings = M.statement_metrics(
        "SELECT r_object_id FROM my_contract WHERE a IN (SELECT x FROM y WHERE z = 1) "
        "AND b IN (SELECT p FROM q WHERE r = 2)")
    assert (siblings.subqueries, siblings.subquery_depth) == (2, 1), (
        "two subqueries side by side are depth 1, not depth 2"
    )


def test_counts_or_predicates_and_ignores_literals():
    m = M.statement_metrics(
        "SELECT r_object_id FROM my_contract WHERE a = 1 OR b = 2 OR c = 3" + BOUNDED)
    assert m.or_predicates == 2
    inside = M.statement_metrics(
        "SELECT r_object_id FROM my_contract WHERE object_name = 'this or that'" + BOUNDED)
    assert inside.or_predicates == 0, "an OR inside a string literal is not an operator"


def test_counts_correlated_subqueries():
    uncorrelated = M.statement_metrics(
        "SELECT r_object_id FROM my_contract WHERE EXISTS (SELECT a FROM b WHERE c = 1)")
    assert uncorrelated.correlated_subqueries == 0
    correlated = M.statement_metrics(
        "SELECT c.r_object_id FROM my_contract c WHERE EXISTS "
        "(SELECT i.r_object_id FROM my_invoice i WHERE i.contract_id = c.r_object_id)")
    assert correlated.correlated_subqueries == 1


def test_counts_non_sargable_predicates_including_inside_literals():
    """The '%' that makes a LIKE non-sargable lives inside a literal, which masking blanks."""
    m = M.statement_metrics(
        "SELECT r_object_id FROM my_contract WHERE object_name LIKE '%inv%' "
        "AND UPPER(owner_name) = 'X'" + BOUNDED)
    assert m.non_sargable == 2, "a leading wildcard and a function-wrapped column are both counted"


def test_counts_projection_and_flags_select_star():
    star = M.statement_metrics("SELECT * FROM my_contract WHERE a = 1")
    assert (star.select_star, star.projected_attributes) == (1, -1)

    listed = M.statement_metrics(
        "SELECT r_object_id, object_name, contract_status FROM my_contract WHERE a = 1")
    assert (listed.select_star, listed.projected_attributes) == (0, 3)

    # count(*) contains a '*' but is not SELECT *.
    counted = M.statement_metrics("SELECT count(*) FROM my_contract WHERE a = 1")
    assert counted.select_star == 0, "count(*) must not be read as SELECT *"


def test_counts_joined_types_and_sort_keys():
    m = M.statement_metrics(
        "SELECT a.r_object_id FROM my_contract a, my_invoice b WHERE b.cid = a.r_object_id "
        "ORDER BY a.object_name, a.r_modify_date DESC" + BOUNDED)
    assert m.joined_types == 2
    assert m.sort_keys == 2


def test_flags_unbounded_and_broad_type():
    bad = M.statement_metrics("SELECT r_object_id FROM dm_sysobject WHERE owner_name = 'x'")
    assert (bad.unbounded, bad.broad_type) == (1, 1)
    good = M.statement_metrics("SELECT r_object_id FROM my_contract WHERE a = 1" + BOUNDED)
    assert (good.unbounded, good.broad_type) == (0, 0)


# ------------------------------------------------------------------------- derived judgements

def test_filtering_early_rating():
    worst = M.statement_metrics("SELECT * FROM dm_sysobject WHERE object_name LIKE '%x%'")
    assert worst.filtering_early == "LOW"
    best = M.statement_metrics(
        "SELECT r_object_id FROM my_contract WHERE contract_status = 'ACTIVE'" + BOUNDED)
    assert best.filtering_early == "HIGH"
    # i_latest_flag alone is not evidence of early filtering — it is barely selective.
    weak = M.statement_metrics(
        "SELECT r_object_id FROM my_contract WHERE i_latest_flag = TRUE" + BOUNDED)
    assert weak.filtering_early == "MEDIUM"


def test_semantic_risk_is_derived_from_the_rules_resolved():
    before = M.Metrics(rule_ids=["DQL-001", "DQL-004"])
    after = M.Metrics(rule_ids=[])
    grade, resolved, introduced = M.semantic_risk(before, after)
    assert grade == "HIGH", "DQL-004 carries a documented semantic delta"
    assert resolved == ["DQL-001", "DQL-004"] and introduced == []

    # DQL-001 alone is a pure projection change: no result-set delta.
    grade, _, _ = M.semantic_risk(M.Metrics(rule_ids=["DQL-001"]), M.Metrics(rule_ids=[]))
    assert grade == "LOW"

    # A rewrite that resolves nothing carries no *derived* risk. That is not the same as safe.
    grade, _, _ = M.semantic_risk(M.Metrics(rule_ids=[]), M.Metrics(rule_ids=[]))
    assert grade == "NONE"


def test_semantic_risk_reports_rules_the_rewrite_introduced():
    grade, resolved, introduced = M.semantic_risk(
        M.Metrics(rule_ids=["DQL-001"]), M.Metrics(rule_ids=["DQL-001", "DQL-037"]))
    assert introduced == ["DQL-037"], "a rewrite that adds a finding must say so"


def test_every_risk_grade_in_the_table_is_known():
    for rule_id, grade in M.SEMANTIC_RISK.items():
        assert grade in M.RISK_ORDER, f"{rule_id} has an unknown risk grade {grade!r}"


def test_risk_table_references_only_real_rules():
    import yaml
    known = {r["id"] for r in yaml.safe_load(
        (ROOT / "tools" / "rules.yaml").read_text(encoding="utf-8"))["rules"]}
    unknown = sorted(set(M.SEMANTIC_RISK) - known)
    assert not unknown, f"SEMANTIC_RISK references rules that do not exist: {unknown}"


# ------------------------------------------------------------------------------- calibration

def test_complexity_ceiling_is_calibrated_against_the_corpus():
    """A ceiling nobody re-checks makes the score look precise while carrying no information."""
    scores = [m.complexity for _, _, m in _statements("before")]
    assert scores, "no statements found in samples/before/"
    assert 7.0 <= max(scores) <= 10.0, (
        f"the worst anti-pattern in the corpus scores {max(scores)}/10 — adjust "
        f"COMPLEXITY_CEILING (currently {M.COMPLEXITY_CEILING}) so the scale spans the corpus"
    )


def test_optimized_corpus_scores_lower_than_the_anti_pattern_corpus():
    before = [m.complexity for _, _, m in _statements("before")]
    after = [m.complexity for _, _, m in _statements("after")]
    mean_before = sum(before) / len(before)
    mean_after = sum(after) / len(after)
    assert mean_after < mean_before, (
        f"optimized corpus mean {mean_after:.1f} is not below the anti-pattern mean "
        f"{mean_before:.1f} — the formula is not measuring what it claims to"
    )


def test_score_is_bounded_and_monotonic():
    """Adding a construct must never lower the score, and nothing may exceed 10."""
    base = M.statement_metrics(
        "SELECT r_object_id FROM my_contract WHERE contract_status = 'A'" + BOUNDED)
    worse = M.statement_metrics(
        "SELECT r_object_id FROM my_contract WHERE contract_status = 'A' "
        "AND ANY keywords = 'k'" + BOUNDED)
    assert worse.complexity > base.complexity

    catastrophic = M.statement_metrics(
        "SELECT * FROM dm_sysobject WHERE ANY keywords = 'a' AND ANY authors = 'b' "
        "AND UPPER(object_name) LIKE '%x%' AND (p = 1 OR q = 2 OR r = 3) "
        "AND a IN (SELECT b FROM c WHERE d IN (SELECT e FROM f WHERE g = 1)) "
        "ORDER BY keywords")
    assert catastrophic.complexity == 10.0, "the scale must cap at 10, not overflow"


# ------------------------------------------------------------------------------------ output

def test_comparison_renders_both_columns_and_the_risk_line():
    before = M.metrics_for_paths(
        [ROOT / "samples" / "before" / "contract-search.dql"], RULES)
    after = M.metrics_for_paths(
        [ROOT / "samples" / "after" / "contract-search.dql"], RULES)
    text = M.render_comparison(before, after)
    for expected in ("Before", "After", "Estimated complexity", "Potential filtering early",
                     "Semantic risk", "Rules resolved", "[HEURISTIC]"):
        assert expected in text, f"missing {expected!r} from the comparison table"


def test_json_output_publishes_the_formula():
    """A consumer must be able to recompute the score, or it is an unauditable number."""
    import json
    before = M.metrics_for_text("SELECT * FROM dm_sysobject WHERE a = 1", RULES)
    after = M.metrics_for_text(
        "SELECT r_object_id FROM my_contract WHERE a = 1" + BOUNDED, RULES)
    doc = json.loads(M.render_json(before, after))
    assert doc["evidence_tag"] == "HEURISTIC"
    assert doc["complexity_ceiling"] == M.COMPLEXITY_CEILING
    assert set(doc["complexity_weights"]) == set(M.COMPLEXITY_WEIGHTS)
    assert doc["delta"]["complexity"] < 0, "the rewrite is simpler, so the delta must be negative"


def test_explain_documents_every_weight():
    text = M.render_explain()
    for name in M.COMPLEXITY_WEIGHTS:
        assert name in text, f"--explain must list the {name} contribution"
    assert "must never be reported as a measurement" in text


def test_aggregate_keeps_the_score_per_statement():
    """Summing raw across a file would call a 5-statement file five times as complex."""
    one = M.statement_metrics("SELECT * FROM dm_sysobject WHERE a = 1")
    agg = M.aggregate([one, one, one])
    assert agg.statements == 3
    assert agg.complexity == one.complexity, "complexity is per statement, not cumulative"
    assert agg.raw_score == one.raw_score
    assert agg.unbounded == 3, "counts, unlike the score, do sum"


# ------------------------------------------------------------------------------------- cli

def test_cli_requires_both_sides_of_a_comparison(capsys):
    assert M.main(["--before", "samples/before/contract-search.dql"]) == 2


def test_cli_comparison_writes_a_report(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(ROOT)
    out = tmp_path / "r.json"
    rc = M.main(["--before", "samples/before/contract-search.dql",
                 "--after", "samples/after/contract-search.dql",
                 "--format", "json", "--out", str(out)])
    assert rc == 0
    import json
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["before"]["statements"] == doc["after"]["statements"] == 5
    assert doc["delta"]["raw_score"] < 0


def test_cli_explain_exits_clean(capsys):
    assert M.main(["--explain"]) == 0
    assert "Complexity score" in capsys.readouterr().out
