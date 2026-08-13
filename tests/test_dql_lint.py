"""
Regression tests for dql_lint.py.

Two layers:
  1. Unit tests — one per rule, asserting it fires on the wrong form and stays silent on the right one.
  2. Corpus regression — every file in samples/before/ must produce its expected rule set, and every
     file in samples/after/ must be clean. This is what stops a rules.yaml edit from silently
     regressing detection.

Run:  python -m pytest tests/ -q
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import dql_lint  # noqa: E402

RULES = dql_lint.load_rules(ROOT / "tools" / "rules.yaml", "unknown")
RULES_SQLSERVER = dql_lint.load_rules(ROOT / "tools" / "rules.yaml", "sqlserver")


def fired(dql: str, rules=RULES) -> set[str]:
    return {f.rule_id for f in dql_lint.lint_text(dql, rules)}


# ------------------------------------------------------------------ statement-level rules

@pytest.mark.parametrize(
    "rule_id, bad, good",
    [
        (
            "DQL-001",
            "SELECT * FROM my_contract WHERE contract_status = 'ACTIVE'",
            "SELECT r_object_id, object_name FROM my_contract WHERE contract_status = 'ACTIVE'",
        ),
        (
            "DQL-002",
            "SELECT r_object_id FROM my_contract WHERE object_name LIKE '%invoice%'",
            "SELECT r_object_id FROM my_contract WHERE object_name LIKE 'invoice%'",
        ),
        (
            "DQL-003",
            "SELECT r_object_id FROM my_contract WHERE UPPER(owner_name) = 'JSMITH'",
            "SELECT r_object_id FROM my_contract WHERE owner_name = 'jsmith'",
        ),
        (
            "DQL-004",
            "SELECT r_object_id FROM my_contract WHERE ANY r_version_label = 'CURRENT'",
            "SELECT r_object_id FROM my_contract WHERE i_latest_flag = TRUE",
        ),
        (
            "DQL-005",
            "SELECT r_object_id FROM dm_sysobject WHERE owner_name = 'jsmith'",
            "SELECT r_object_id FROM my_contract WHERE owner_name = 'jsmith'",
        ),
        (
            "DQL-007",
            "SELECT r_object_id FROM my_contract WHERE FOLDER('/Legal', DESCEND)",
            "SELECT r_object_id FROM my_contract WHERE FOLDER('/Legal/2026/Active')",
        ),
        (
            "DQL-008",
            "SELECT r_object_id FROM my_contract WHERE ANY keywords = 'a' AND ANY parties = 'b'",
            "SELECT r_object_id FROM my_contract WHERE ANY keywords = 'a'",
        ),
        (
            "DQL-011",
            "SELECT DISTINCT r_object_id FROM my_contract WHERE ANY keywords = 'urgent'",
            "SELECT r_object_id FROM my_contract WHERE i_latest_flag = TRUE",
        ),
        (
            "DQL-013",
            "SELECT r_object_id FROM my_contract "
            "WHERE r_object_id NOT IN (SELECT r_object_id FROM my_archive)",
            "SELECT r_object_id FROM my_contract WHERE i_latest_flag = TRUE",
        ),
        (
            "DQL-017",
            "SELECT r_object_id FROM my_invoice WHERE invoice_date > '2026-01-01'",
            "SELECT r_object_id FROM my_invoice "
            "WHERE invoice_date > DATE('01/01/2026 00:00:00','mm/dd/yyyy hh:mi:ss')",
        ),
        (
            "DQL-029",
            "SELECT r_object_id, object_name FROM my_invoice",
            "SELECT r_object_id FROM my_invoice WHERE i_latest_flag = TRUE",
        ),
        (
            "DQL-031",
            "SELECT r_object_id FROM dm_document WHERE r_object_type = 'my_contract'",
            "SELECT r_object_id FROM my_contract WHERE i_latest_flag = TRUE",
        ),
    ],
)
def test_rule_fires_on_bad_and_not_on_good(rule_id, bad, good):
    assert rule_id in fired(bad), f"{rule_id} should fire on the anti-pattern"
    assert rule_id not in fired(good), f"{rule_id} false-positive on the corrected form"


def test_dql_006_bounded_query_is_clean():
    bounded = ("SELECT r_object_id FROM my_contract WHERE i_latest_flag = TRUE "
               "ENABLE (RETURN_TOP 50, OPTIMIZE_TOP 50)")
    assert "DQL-006" not in fired(bounded)


def test_dql_006_fires_on_unbounded_query():
    assert "DQL-006" in fired("SELECT r_object_id FROM my_contract WHERE i_latest_flag = TRUE")


def test_dql_006_and_dql_029_partition_the_problem():
    """One defect, one finding. An unfiltered statement is DQL-029 only, not DQL-029 + DQL-006."""
    unfiltered = fired("SELECT r_object_id, object_name FROM my_invoice")
    assert "DQL-029" in unfiltered
    assert "DQL-006" not in unfiltered, "an unfiltered statement must not also be reported as unbounded"

    filtered_unbounded = fired("SELECT r_object_id FROM my_invoice WHERE i_latest_flag = TRUE")
    assert "DQL-006" in filtered_unbounded
    assert "DQL-029" not in filtered_unbounded


def test_dql_014_unconstrained_count():
    assert "DQL-014" in fired("SELECT count(*) FROM dm_sysobject")
    assert "DQL-014" not in fired("SELECT count(*) FROM my_contract WHERE i_latest_flag = TRUE")


def test_dql_019_cartesian_product():
    assert "DQL-019" in fired("SELECT a.r_object_id FROM my_contract a, my_invoice b WHERE a.x = 1")
    assert "DQL-019" not in fired(
        "SELECT a.r_object_id FROM my_contract a, my_invoice b "
        "WHERE a.r_object_id = b.contract_id"
    )


def test_dql_009_hint_requires_justification():
    unjustified = "SELECT r_object_id FROM my_contract WHERE x = 1 ENABLE (FORCE_ORDER)"
    assert "DQL-009" in fired(unjustified)


def test_dql_028_is_gated_to_sqlserver():
    stmt = "SELECT r_object_id FROM my_contract WHERE x = 1 ENABLE (UNCOMMITTED_READ)"
    assert "DQL-028" in fired(stmt, RULES_SQLSERVER)
    oracle_rules = dql_lint.load_rules(ROOT / "tools" / "rules.yaml", "oracle")
    assert "DQL-028" not in fired(stmt, oracle_rules)


# ------------------------------------------------------------------------ extraction

def test_extracts_dql_from_java_string_concatenation(tmp_path: Path):
    src = tmp_path / "X.java"
    src.write_text(
        'String dql = "SELECT * FROM my_contract "\n'
        '           + "WHERE r_object_id = \'" + id + "\'";\n',
        encoding="utf-8",
    )
    ids = {f.rule_id for f in dql_lint.lint([src], RULES)}
    assert "DQL-001" in ids


def test_extracts_dql_from_xml_configuration(tmp_path: Path):
    src = tmp_path / "d2-config.xml"
    src.write_text(
        '<valueAssistance query="SELECT * FROM my_contract WHERE i_latest_flag = TRUE"/>',
        encoding="utf-8",
    )
    ids = {f.rule_id for f in dql_lint.lint([src], RULES)}
    assert {"DQL-001", "DQL-006"} <= ids


def test_java_findings_anchor_to_the_matching_line(tmp_path: Path):
    src = tmp_path / "Y.java"
    src.write_text(
        "package a;\n\n\nclass Y {\n"
        '  void m() { IDfCollection c = q.execute(s, IDfQuery.DF_READ_QUERY); }\n}\n',
        encoding="utf-8",
    )
    findings = [f for f in dql_lint.lint([src], RULES) if f.rule_id == "DQL-010"]
    assert findings and findings[0].line > 1, "java findings must not all anchor to line 1"


# ------------------------------------------------------------------------ suppression

def test_suppression_with_reason_silences_the_rule(tmp_path: Path):
    src = tmp_path / "s.dql"
    src.write_text(
        '-- dql-lint:disable=DQL-006 reason="batch job, bounded by date window"\n'
        "SELECT r_object_id FROM my_contract WHERE i_latest_flag = TRUE\n",
        encoding="utf-8",
    )
    assert "DQL-006" not in {f.rule_id for f in dql_lint.lint([src], RULES)}


def test_suppression_without_reason_is_itself_a_finding(tmp_path: Path):
    src = tmp_path / "s.dql"
    src.write_text(
        "-- dql-lint:disable=DQL-006\n"
        "SELECT r_object_id FROM my_contract WHERE i_latest_flag = TRUE\n",
        encoding="utf-8",
    )
    assert "DQL-000" in {f.rule_id for f in dql_lint.lint([src], RULES)}


# ------------------------------------------------------------------- corpus regression

def test_before_corpus_produces_blockers():
    findings = dql_lint.lint(dql_lint.iter_files([str(ROOT / "samples" / "before")]), RULES)
    assert any(f.severity == "blocker" for f in findings)
    ids = {f.rule_id for f in findings}
    # The corpus is calibrated to exercise these; a rules edit that drops one is a regression.
    for expected in ("DQL-001", "DQL-002", "DQL-004", "DQL-008", "DQL-010", "DQL-022", "DQL-023"):
        assert expected in ids, f"{expected} no longer fires on the calibration corpus"


def test_exclude_skips_the_fixture_corpus():
    """The CI gate excludes samples/before/; without that the deliberate fixtures fail the build."""
    paths = dql_lint.iter_files([str(ROOT / "samples")], exclude=["samples/before/**"])
    assert paths, "exclusion should not empty the whole sample tree"
    assert not [p for p in paths if "before" in p.parts], "samples/before/ should be excluded"
    assert dql_lint.lint(paths, RULES) == [], "the remaining sample tree should gate clean"


@pytest.mark.parametrize(
    "pattern",
    ["samples/before", "samples/before/", "samples/before/*", "samples/before/**"],
)
def test_exclude_directory_pattern_forms_are_equivalent(pattern):
    assert dql_lint.is_excluded(Path("samples/before/contract-search.dql"), [pattern])
    assert not dql_lint.is_excluded(Path("samples/after/contract-search.dql"), [pattern])


def test_changed_only_with_no_changes_lints_nothing(tmp_path: Path, monkeypatch):
    """An empty diff must lint nothing, not escalate into a full-repository scan."""
    monkeypatch.setattr(dql_lint, "changed_files", lambda base: [])
    monkeypatch.chdir(ROOT)
    rc = dql_lint.main(["--changed-only", "--base", "irrelevant", "--fail-on", "blocker",
                        "--format", "json", "--out", str(tmp_path / "r.json")])
    assert rc == 0
    import json
    assert json.loads((tmp_path / "r.json").read_text())["findings"] == []


def test_changed_only_falls_back_to_full_scan_when_diff_fails(tmp_path: Path, monkeypatch):
    """A failed diff (None) is 'cannot tell' and must still scan, honouring --exclude."""
    monkeypatch.setattr(dql_lint, "changed_files", lambda base: None)
    monkeypatch.chdir(ROOT)
    out = tmp_path / "r.json"
    rc = dql_lint.main(["--changed-only", "--base", "nope", "--fail-on", "blocker",
                        "--exclude", "samples/before/**",
                        "--format", "json", "--out", str(out)])
    import json
    findings = json.loads(out.read_text())["findings"]
    assert not [f for f in findings if "before" in f["path"]]
    assert rc == 0, "a full scan with the fixture corpus excluded must not gate the build"


def test_after_corpus_is_clean():
    findings = dql_lint.lint(dql_lint.iter_files([str(ROOT / "samples" / "after")]), RULES)
    assert findings == [], f"optimized corpus should be clean, got {[f.rule_id for f in findings]}"


# ------------------------------------------------------------------------ output formats

def test_sarif_output_is_wellformed():
    import json
    findings = dql_lint.lint(dql_lint.iter_files([str(ROOT / "samples" / "before")]), RULES)
    doc = json.loads(dql_lint.render_sarif(findings, RULES))
    assert doc["version"] == "2.1.0"
    assert doc["runs"][0]["results"]
    declared = {r["id"] for r in doc["runs"][0]["tool"]["driver"]["rules"]}
    used = {r["ruleId"] for r in doc["runs"][0]["results"]}
    assert used <= declared, "every referenced rule must be declared in the SARIF driver"


def test_every_rule_has_rationale_and_remediation():
    for r in RULES:
        assert r.rationale.strip(), f"{r.id} is missing a rationale"
        assert r.remediation.strip(), f"{r.id} is missing a remediation"
        assert r.severity in dql_lint.SEVERITY_ORDER, f"{r.id} has an invalid severity"


# --------------------------------------------------------------- catalogue/doc consistency

def test_every_rule_is_documented():
    doc = (ROOT / "docs" / "dql-antipatterns.md").read_text(encoding="utf-8")
    import yaml
    raw = yaml.safe_load((ROOT / "tools" / "rules.yaml").read_text(encoding="utf-8"))
    for rule in raw["rules"]:
        assert rule["id"] in doc, f"{rule['id']} is in rules.yaml but not in dql-antipatterns.md"
        assert f'id="{rule["doc_anchor"]}"' in doc, f"missing anchor for {rule['id']}"


def test_documented_severities_match_rules_yaml():
    import re as _re
    import yaml
    doc = (ROOT / "docs" / "dql-antipatterns.md").read_text(encoding="utf-8")
    raw = yaml.safe_load((ROOT / "tools" / "rules.yaml").read_text(encoding="utf-8"))
    for rule in raw["rules"]:
        block = _re.search(
            rf'### {rule["id"]} —.*?\n\*\*(\w+)', doc, _re.DOTALL)
        # find the severity line belonging to this specific rule heading
        m = _re.search(rf'### {rule["id"]} [^\n]*\n\*\*(?P<sev>\w+)', doc)
        assert m, f"no severity line found for {rule['id']} in the catalogue"
        assert m.group("sev") == rule["severity"], (
            f"{rule['id']}: catalogue says {m.group('sev')}, rules.yaml says {rule['severity']}"
        )
