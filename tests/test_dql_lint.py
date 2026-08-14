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


# ------------------------------------------------------------------ analyzer-backed rules
#
# DQL-015, DQL-032, DQL-033, DQL-034 and DQL-035 are decided by structural analyzers rather than
# regexes. Their negative cases matter more than their positive ones: an analyzer that over-fires
# is worse than no analyzer, because it teaches the guild to ignore the gate.

BOUNDED = " ENABLE (RETURN_TOP 10, OPTIMIZE_TOP 10)"
STEM = "SELECT r_object_id FROM my_contract WHERE "


@pytest.mark.parametrize(
    "case, dql, note_fragment",
    [
        ("duplicate predicate",
         "contract_status = 'ACTIVE' AND contract_status = 'ACTIVE'", "stated twice"),
        ("contradictory equality",
         "contract_status = 'ACTIVE' AND contract_status = 'DRAFT'", "always empty"),
        ("two lower bounds", "contract_value > 100 AND contract_value > 5", "two lower bounds"),
        ("two upper bounds", "contract_value < 100 AND contract_value <= 900", "two upper bounds"),
        ("empty numeric range", "contract_value > 900 AND contract_value < 100", "is empty"),
        ("empty date range",
         "invoice_date >= DATE('01/02/2026 00:00:00','mm/dd/yyyy hh:mi:ss') "
         "AND invoice_date < DATE('01/01/2026 00:00:00','mm/dd/yyyy hh:mi:ss')", "is empty"),
        ("subsumed LIKE prefixes",
         "object_name LIKE 'inv%' AND object_name LIKE 'invoice%'", "subsumes"),
        ("disjoint LIKE prefixes",
         "object_name LIKE 'inv%' AND object_name LIKE 'contract%'", "cannot both hold"),
    ],
)
def test_dql_033_fires_and_explains_which_pair(case, dql, note_fragment):
    findings = [f for f in dql_lint.lint_text(STEM + dql + BOUNDED, RULES) if f.rule_id == "DQL-033"]
    assert findings, f"DQL-033 should fire on {case}"
    assert note_fragment in findings[0].rationale, (
        f"{case}: the finding must name the specific pair, got {findings[0].rationale!r}"
    )


@pytest.mark.parametrize(
    "case, dql",
    [
        # The half-open range is the prescribed form in DQL-017. Reporting it would put two rules in
        # direct conflict, so this is the single most important negative in the suite.
        ("half-open date range",
         "invoice_date >= DATE('01/01/2026 00:00:00','mm/dd/yyyy hh:mi:ss') "
         "AND invoice_date < DATE('01/02/2026 00:00:00','mm/dd/yyyy hh:mi:ss')"),
        ("non-empty numeric range", "contract_value > 5 AND contract_value < 900"),
        ("distinct attributes", "contract_status = 'ACTIVE' AND owner_name = 'jsmith'"),
        # A disjunction invalidates every subsumption inference, so the analyzer must decline.
        ("top-level OR present",
         "(contract_status = 'A' OR contract_status = 'B') AND owner_name = 'jsmith'"),
        # Unorderable bounds: claiming an empty range here would be a guess.
        ("bind parameters", "contract_value > :lo AND contract_value < :hi"),
        ("unparseable date form", "invoice_date > DATE('now') AND invoice_date < DATE('today')"),
        ("same value, different attributes", "title = 'x' AND subject = 'x'"),
    ],
)
def test_dql_033_declines_what_it_cannot_prove(case, dql):
    assert "DQL-033" not in fired(STEM + dql + BOUNDED), f"DQL-033 false-positive on {case}"


def test_dql_034_fires_only_on_genuine_nesting():
    nested = (STEM + "r_object_id IN (SELECT contract_id FROM my_link "
                     "WHERE root_id IN (SELECT r_object_id FROM my_root WHERE region = 'EMEA'))")
    assert "DQL-034" in fired(nested + BOUNDED)
    # One level of IN (SELECT ...) is the prescribed remediation for DQL-008. If DQL-034 fired on it
    # the catalogue would be telling authors to introduce a violation to fix another one.
    single = STEM + "r_object_id IN (SELECT r_object_id FROM my_contract WHERE ANY kw = 'a')"
    assert "DQL-034" not in fired(single + BOUNDED)


def test_dql_034_does_not_fire_on_sibling_subqueries():
    """Two IN subqueries side by side are depth 1, not depth 2."""
    siblings = (STEM + "r_object_id IN (SELECT contract_id FROM my_link WHERE x = 1) "
                       "AND owner_name IN (SELECT user_name FROM dm_user WHERE user_state = 0)")
    assert "DQL-034" not in fired(siblings + BOUNDED)


def test_dql_015_reports_only_multi_attribute_or_groups():
    spanning = fired(STEM + "object_name = 'a' OR subject = 'a'" + BOUNDED)
    assert "DQL-015" in spanning
    # An OR on one attribute is an IN-list candidate, not a lost access path.
    assert "DQL-015" not in fired(
        STEM + "contract_status IN ('A', 'B') AND i_latest_flag = TRUE" + BOUNDED)
    assert "DQL-015" not in fired(
        STEM + "(contract_status = 'A' OR contract_status = 'B') AND i_latest_flag = TRUE" + BOUNDED)


def test_dql_015_finds_or_groups_nested_in_parentheses():
    nested = STEM + "i_latest_flag = TRUE AND (title = 'a' OR subject = 'b')" + BOUNDED
    findings = [f for f in dql_lint.lint_text(nested, RULES) if f.rule_id == "DQL-015"]
    assert findings, "an OR inside parentheses is still an OR spanning two attributes"
    assert "subject" in findings[0].rationale and "title" in findings[0].rationale


def test_dql_015_ignores_or_inside_a_string_literal():
    """`'a or b'` is a value, not a disjunction. Literal masking is what makes this hold."""
    assert "DQL-015" not in fired(STEM + "object_name = 'a or b'" + BOUNDED)


def test_dql_035_distinguishes_uncorrelated_from_off_key():
    uncorrelated = [f for f in dql_lint.lint_text(
        STEM + "EXISTS (SELECT r_object_id FROM my_archive WHERE x = 1)" + BOUNDED, RULES)
        if f.rule_id == "DQL-035"]
    assert uncorrelated and "uncorrelated" in uncorrelated[0].rationale

    off_key = [f for f in dql_lint.lint_text(
        "SELECT c.r_object_id FROM my_contract c WHERE EXISTS (SELECT i.r_object_id "
        "FROM my_invoice i WHERE i.contract_code = c.contract_code)" + BOUNDED, RULES)
        if f.rule_id == "DQL-035"]
    assert off_key and "rather than on r_object_id" in off_key[0].rationale


def test_dql_035_accepts_a_key_correlated_exists():
    """This is the target form of the DQL-013 rewrite, so it must be silent."""
    good = ("SELECT c.r_object_id FROM my_contract c WHERE EXISTS (SELECT i.r_object_id "
            "FROM my_invoice i WHERE i.contract_id = c.r_object_id)" + BOUNDED)
    assert "DQL-035" not in fired(good)


def test_dql_032_separates_projection_from_where_subqueries():
    in_projection = ("SELECT r_object_id, (SELECT count(*) FROM my_invoice "
                     "WHERE contract_id = c.r_object_id) FROM my_contract c "
                     "WHERE c.i_latest_flag = TRUE" + BOUNDED)
    assert "DQL-032" in fired(in_projection)
    # A subquery in the WHERE clause is normal and is not this rule.
    in_where = STEM + "r_object_id IN (SELECT contract_id FROM my_link WHERE x = 1)" + BOUNDED
    assert "DQL-032" not in fired(in_where)


@pytest.mark.parametrize(
    "case, dql",
    [
        ("ACL table queried directly", "SELECT r_object_id, object_name FROM dm_acl WHERE x = 1"),
        ("group membership explosion", STEM + "ANY i_all_users_names = 'legal_team'"),
        ("ACL entry inspection", "SELECT r_accessor_name FROM dm_acl WHERE object_name = 'a'"),
        ("acl_name predicate", STEM + "acl_name = 'contract_acl'"),
        ("acl_domain predicate", STEM + "acl_domain = 'dm_dbo'"),
    ],
)
def test_dql_036_fires_on_each_acl_form(case, dql):
    assert "DQL-036" in fired(dql + BOUNDED), f"DQL-036 should fire on {case}"


def test_dql_036_is_silent_on_a_query_that_leaves_security_to_the_views():
    assert "DQL-036" not in fired(
        STEM + "contract_status = 'ACTIVE' AND i_latest_flag = TRUE" + BOUNDED)


def test_dql_012_fires_on_repeating_sort_only():
    assert "DQL-012" in fired(STEM + "i_latest_flag = TRUE ORDER BY keywords" + BOUNDED)
    assert "DQL-012" not in fired(STEM + "i_latest_flag = TRUE ORDER BY r_modify_date DESC" + BOUNDED)
    # ANY + ORDER BY is common and often unavoidable; DQL-008/DQL-011 own that cost, not DQL-012.
    assert "DQL-012" not in fired(
        STEM + "ANY keywords = 'a' AND i_latest_flag = TRUE ORDER BY r_modify_date DESC" + BOUNDED)


def test_analyzer_findings_carry_a_note():
    """The note is what makes one rule id usable across several structural shapes."""
    f = [x for x in dql_lint.lint_text(
        STEM + "contract_status = 'A' AND contract_status = 'A'" + BOUNDED, RULES)
        if x.rule_id == "DQL-033"][0]
    assert "Found here:" in f.rationale


def test_unknown_analyzer_name_is_rejected_at_load_time(tmp_path: Path):
    """A typo in `analyzer:` must fail loudly, not silently disable the rule."""
    bad = tmp_path / "rules.yaml"
    bad.write_text(
        'version: "0"\nrules:\n'
        '  - id: DQL-999\n    title: t\n    severity: minor\n    scope: dql\n'
        '    applies_to: all\n    detect:\n      analyzer: no_such_analyzer\n'
        '    rationale: r\n    remediation: r\n    doc_anchor: dql-999\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unknown analyzer"):
        dql_lint.load_rules(bad, "unknown")


def test_mask_literals_preserves_every_index():
    """Analyzers slice the original text using offsets found in the mask, so lengths must match."""
    text = "WHERE object_name = 'a and (b) or c' AND x = 1"
    masked = dql_lint.mask_literals(text)
    assert len(masked) == len(text)
    assert "and (b) or" not in masked, "literal contents must be blanked"
    assert masked.count("'") == 2, "the quote characters themselves stay in place"
    assert masked.endswith("AND x = 1"), "text outside the literal is untouched"


def test_mask_literals_handles_escaped_quotes():
    text = "WHERE object_name = 'O''Brien AND x' AND y = 2"
    masked = dql_lint.mask_literals(text)
    assert len(masked) == len(text)
    assert masked.endswith("AND y = 2")
    assert "Brien" not in masked, "an escaped '' must not be read as closing the literal"


def test_where_span_stops_at_the_enable_clause():
    text = dql_lint.normalize(
        "SELECT r_object_id FROM my_contract WHERE a = 1 ORDER BY b ENABLE (RETURN_TOP 5)")
    lo, hi = dql_lint.where_span(dql_lint.mask_literals(text))
    clause = text[lo:hi]
    assert "a = 1" in clause
    assert "order by" not in clause.lower() and "enable" not in clause.lower()


# ------------------------------------------------------- shape, set ops, versions, virtual docs

def test_dql_037_row_based_requires_an_acknowledged_shape_change(tmp_path: Path):
    silent = tmp_path / "a.dql"
    silent.write_text(
        "SELECT r_object_id FROM my_contract WHERE ANY keywords = 'a'\n"
        " ENABLE (ROW_BASED, RETURN_TOP 100, OPTIMIZE_TOP 100)\n", encoding="utf-8")
    assert "DQL-037" in {f.rule_id for f in dql_lint.lint([silent], RULES)}

    acknowledged = tmp_path / "b.dql"
    acknowledged.write_text(
        "-- semantic-delta: returns one row per keywords value; the CSV consumer wants that.\n"
        "SELECT r_object_id FROM my_contract WHERE ANY keywords = 'a'\n"
        " ENABLE (ROW_BASED, RETURN_TOP 100, OPTIMIZE_TOP 100)\n", encoding="utf-8")
    assert "DQL-037" not in {f.rule_id for f in dql_lint.lint([acknowledged], RULES)}, (
        "the -- semantic-delta: escape hatch must work, or the rule is unusable"
    )


def test_dql_037_is_not_satisfied_by_an_unrelated_comment(tmp_path: Path):
    """A plain comment is stripped by normalize(), so it must not silence the rule."""
    src = tmp_path / "c.dql"
    src.write_text(
        "-- we know this is row based, it's fine\n"
        "SELECT r_object_id FROM my_contract WHERE ANY keywords = 'a'\n"
        " ENABLE (ROW_BASED, RETURN_TOP 100)\n", encoding="utf-8")
    assert "DQL-037" in {f.rule_id for f in dql_lint.lint([src], RULES)}


def test_dql_038_distinguishes_union_from_union_all():
    both = ("SELECT r_object_id FROM my_contract WHERE a = 1 "
            "{} SELECT r_object_id FROM my_invoice WHERE b = 2")
    assert "DQL-038" in fired(both.format("UNION"))
    assert "DQL-038" not in fired(both.format("UNION ALL"))


def test_dql_039_requires_a_version_discriminator():
    stem = "SELECT r_object_id FROM my_contract WHERE i_chronicle_id = '0900001234'"
    assert "DQL-039" in fired(stem + BOUNDED)
    # Either discriminator satisfies it: the current version, or an explicit symbolic label.
    assert "DQL-039" not in fired(stem + " AND i_latest_flag = TRUE" + BOUNDED)
    assert "DQL-039" not in fired(stem + " AND ANY r_version_label = '1.3'" + BOUNDED)


def test_dql_040_fires_on_virtual_document_traversal():
    for construct in ("IN DOCUMENT ID('0900001234') DESCEND",
                      "IN ASSEMBLY ID('0900001234')",
                      "IN DOCUMENT ID('0900001234') USE ASSEMBLIES"):
        assert "DQL-040" in fired(
            f"SELECT r_object_id FROM dm_document WHERE {construct}" + BOUNDED), construct
    assert "DQL-040" not in fired(STEM + "contract_status = 'ACTIVE'" + BOUNDED)


def test_directive_comments_are_the_only_ones_that_survive():
    """The set of surviving markers is a contract between normalize() and the rules that use it."""
    assert set(dql_lint.DIRECTIVE_COMMENTS) == {"hint", "semantic-delta"}
    for directive in dql_lint.DIRECTIVE_COMMENTS:
        out = dql_lint.normalize(f"-- {directive}: some prose here\nSELECT a FROM b WHERE c = 1")
        assert f"-- {directive}:" in out, f"{directive} marker must survive"
        assert "prose" not in out, f"{directive} prose must not survive"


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


def test_dql_009_accepts_a_justified_hint_in_a_dql_file(tmp_path: Path):
    """The `-- hint:` escape hatch must actually work.

    normalize() used to strip every comment before matching, so DQL-009's none_of clause could never
    be satisfied from a .dql file and the rule fired on correctly justified hints — telling authors
    to do the one thing the catalogue asks for and then reporting them for it.
    """
    src = tmp_path / "h.dql"
    src.write_text(
        "-- hint: forces the my_contract_s driver; without it the plan degrades 20x.\n"
        "--       Review by 2027-02-01.\n"
        "SELECT r_object_id FROM my_contract WHERE contract_status = 'ACTIVE'\n"
        " ENABLE (FORCE_ORDER, RETURN_TOP 50, OPTIMIZE_TOP 50)\n",
        encoding="utf-8",
    )
    assert "DQL-009" not in {f.rule_id for f in dql_lint.lint([src], RULES)}


def test_normalize_keeps_the_hint_marker_but_discards_its_prose():
    """A reviewer's explanation must not be able to trigger or satisfy another rule."""
    out = dql_lint.normalize(
        "-- hint: avoids a SELECT * over dm_sysobject\n"
        "SELECT r_object_id FROM my_contract WHERE x = 1\n"
    )
    assert "-- hint:" in out, "the marker must survive for DQL-009 to see it"
    assert "dm_sysobject" not in out, "the prose must not reach the matcher"
    assert "avoids" not in out
    # A plain comment is still stripped entirely.
    assert "TODO" not in dql_lint.normalize("-- TODO fix this\nSELECT a FROM b WHERE c = 1")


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
    for expected in ("DQL-001", "DQL-002", "DQL-004", "DQL-008", "DQL-010", "DQL-022", "DQL-023",
                     # Syntax, semantics and structure added in rules 1.1.0.
                     "DQL-012", "DQL-015", "DQL-032", "DQL-033", "DQL-034", "DQL-035", "DQL-036"):
        assert expected in ids, f"{expected} no longer fires on the calibration corpus"


def test_every_detected_rule_is_exercised_by_the_corpus():
    """A rule nothing exercises is a rule nobody notices has broken.

    Scoped to dql-scope rules: the java-scope ones are exercised by ContractService.java, and the
    SQL Server rule is gated off under --rdbms unknown.
    """
    import yaml
    raw = yaml.safe_load((ROOT / "tools" / "rules.yaml").read_text(encoding="utf-8"))
    detected = {r["id"] for r in raw["rules"]
                if r.get("scope", "dql") == "dql" and r.get("applies_to", "all") == "all"}
    fired_ids = {f.rule_id for f in
                 dql_lint.lint(dql_lint.iter_files([str(ROOT / "samples" / "before")]), RULES)}
    missing = sorted(detected - fired_ids)
    assert not missing, (
        f"no calibration sample exercises {missing} — add one to samples/before/ so a future "
        f"rules.yaml edit that breaks the rule fails this test"
    )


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
