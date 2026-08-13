"""
Regression tests for the dctm-dql-mcp policy layer.

These cover the guarantees AGENTS.md states as hard prohibitions — SELECT-only, no production
measurement — so that they are properties of the code rather than of the prompt.

policy.py deliberately imports nothing from the MCP SDK, so this suite runs in CI with only
pyyaml and pytest installed.

Run:  python -m pytest tests/ -q
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp" / "dctm-dql-mcp"))

from dctm_dql_mcp import policy  # noqa: E402
from dctm_dql_mcp.policy import Config, Refused  # noqa: E402


# ------------------------------------------------------------------ SELECT-only: true positives

@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE my_contract OBJECTS SET contract_status = 'X'",
        "DELETE my_contract OBJECTS WHERE r_object_id = '0900'",
        "CREATE TYPE my_thing (a string(16))",
        "EXECUTE exec_sql WITH query = 'drop table dm_sysobject_s'",
        "  -- harmless comment\n  DROP TYPE my_contract",
        "/* SELECT */ UPDATE my_contract OBJECTS SET a = 1",
    ],
)
def test_mutating_statements_are_refused(statement):
    with pytest.raises(Refused):
        policy.require_select(statement)


def test_stacked_statements_are_refused():
    with pytest.raises(Refused):
        policy.require_select("SELECT r_object_id FROM my_doc; DELETE my_doc OBJECTS")


def test_forbidden_keyword_inside_a_select_is_refused():
    """Defence in depth: a mutating keyword may not appear anywhere in the statement body."""
    with pytest.raises(Refused):
        policy.require_select("SELECT r_object_id FROM my_doc WHERE x = (DELETE FROM y)")


def test_comment_stripping_defeats_comment_based_evasion():
    with pytest.raises(Refused):
        policy.require_select("-- SELECT r_object_id FROM my_doc\nDROP TYPE my_contract")


# ----------------------------------------------------------------- SELECT-only: false positives

@pytest.mark.parametrize(
    "statement",
    [
        # A mutating word as part of a longer identifier is not a mutating statement.
        "SELECT r_object_id, last_update FROM my_doc WHERE i_latest_flag = TRUE",
        "SELECT r_object_id FROM my_doc WHERE update_status = 'open'",
        "SELECT r_object_id, a_delete_marker, create_ts FROM my_doc",
        # A mutating word inside a string literal is data, not structure.
        "SELECT r_object_id FROM my_doc WHERE object_name = 'Q3 UPDATE deck'",
        "SELECT r_object_id FROM my_doc WHERE object_name = 'DROP shipment'",
        "SELECT r_object_id FROM my_doc WHERE subject = 'insert; delete; alter'",
        # An escaped quote inside a literal must not desynchronize the mask.
        "SELECT r_object_id FROM my_doc WHERE object_name = 'O''Brien DELETE notes'",
        # A semicolon inside a literal is not a statement separator.
        "SELECT r_object_id FROM my_doc WHERE object_name = 'a;b'",
    ],
)
def test_legitimate_selects_are_not_refused(statement):
    assert policy.require_select(statement).startswith("SELECT")


def test_the_reported_false_positive_is_fixed():
    """The exact statement from the defect report: `last_update` no longer trips the UPDATE check."""
    stmt = "SELECT r_object_id, last_update FROM my_doc WHERE i_latest_flag = TRUE"
    assert policy.require_select(stmt) == stmt


def test_trailing_semicolon_is_tolerated():
    assert policy.require_select("SELECT r_object_id FROM my_doc;").endswith("my_doc")


# --------------------------------------------------------------------------- raw SQL gate

def test_readonly_sql_accepts_select_and_with():
    assert policy.require_readonly_sql("SELECT 1 FROM dual")
    assert policy.require_readonly_sql("WITH t AS (SELECT 1 FROM dual) SELECT * FROM t")


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE dm_sysobject_s SET object_name = 'x'",
        "SELECT 1 FROM dual; DROP TABLE dm_sysobject_s",
        "TRUNCATE TABLE dm_sysobject_s",
    ],
)
def test_readonly_sql_refuses_everything_else(sql):
    with pytest.raises(Refused):
        policy.require_readonly_sql(sql)


# --------------------------------------------------------------------------- literal masking

def test_mask_literals_preserves_offsets():
    src = "SELECT a FROM t WHERE n = 'UPDATE' AND m = 2"
    masked = policy.mask_literals(src)
    assert len(masked) == len(src), "offsets must be preserved so matches index into the original"
    assert "UPDATE" not in masked
    assert masked.index("AND m = 2") == src.index("AND m = 2")


# ------------------------------------------------------------------------ RETURN_TOP ceiling

def test_bound_adds_a_ceiling_when_absent():
    assert policy.bound("SELECT a FROM t", 100).endswith("ENABLE (RETURN_TOP 100)")


def test_bound_respects_an_existing_ceiling():
    stmt = "SELECT a FROM t ENABLE (RETURN_TOP 10)"
    assert policy.bound(stmt, 100) == stmt


def test_bound_merges_into_an_existing_enable_clause():
    out = policy.bound("SELECT a FROM t ENABLE (ROW_BASED)", 100)
    assert out == "SELECT a FROM t ENABLE (RETURN_TOP 100, ROW_BASED)"


def test_bound_ignores_an_enable_inside_a_string_literal():
    stmt = "SELECT a FROM t WHERE note = 'see ENABLE (RETURN_TOP 5)'"
    assert policy.bound(stmt, 100) == stmt + " ENABLE (RETURN_TOP 100)"


# ------------------------------------------------------------- production interlock: fail closed

def _config_file(tmp_path: Path, repositories: dict, backends: dict | None = None) -> str:
    path = tmp_path / "dctm-mcp.config.json"
    body: dict = {"repositories": repositories}
    if backends is not None:
        body["backends"] = backends
    path.write_text(json.dumps(body), encoding="utf-8")
    return str(path)


def test_missing_config_is_treated_as_production():
    """The shipped default: .vscode/mcp.json points at a gitignored file that may not exist."""
    cfg = Config.load({"DCTM_REST_URL": "https://x", "DCTM_DOCBASE": "DEV"})
    assert cfg.production and cfg.grounding_blocked
    assert "DCTM_CONFIG is not set" in cfg.production_reason


def test_config_path_that_does_not_exist_is_treated_as_production(tmp_path: Path):
    cfg = Config.load({"DCTM_DOCBASE": "DEV", "DCTM_CONFIG": str(tmp_path / "absent.json")})
    assert cfg.grounding_blocked
    assert "does not exist" in cfg.production_reason


def test_unreadable_config_is_treated_as_production(tmp_path: Path):
    bad = tmp_path / "broken.json"
    bad.write_text("{not json", encoding="utf-8")
    cfg = Config.load({"DCTM_DOCBASE": "DEV", "DCTM_CONFIG": str(bad)})
    assert cfg.grounding_blocked
    assert "could not be read" in cfg.production_reason


def test_unlisted_docbase_is_treated_as_production(tmp_path: Path):
    path = _config_file(tmp_path, {"DEV_DOCBASE": {"production": False}})
    cfg = Config.load({"DCTM_DOCBASE": "SOMETHING_ELSE", "DCTM_CONFIG": path})
    assert cfg.grounding_blocked
    assert "not listed" in cfg.production_reason


def test_unset_docbase_is_treated_as_production(tmp_path: Path):
    path = _config_file(tmp_path, {"DEV_DOCBASE": {"production": False}})
    cfg = Config.load({"DCTM_CONFIG": path})
    assert cfg.grounding_blocked
    assert "DCTM_DOCBASE is not set" in cfg.production_reason


def test_listed_entry_without_a_production_flag_is_treated_as_production(tmp_path: Path):
    path = _config_file(tmp_path, {"DEV_DOCBASE": {"description": "dev"}})
    cfg = Config.load({"DCTM_DOCBASE": "DEV_DOCBASE", "DCTM_CONFIG": path})
    assert cfg.grounding_blocked
    assert "does not declare a production flag" in cfg.production_reason


def test_docbase_match_is_case_insensitive(tmp_path: Path):
    """A case mismatch must not silently disable the interlock — in either direction."""
    path = _config_file(tmp_path, {"PROD_DOCBASE": {"production": True}})
    cfg = Config.load({"DCTM_DOCBASE": "prod_docbase", "DCTM_CONFIG": path})
    assert cfg.production and cfg.grounding_blocked
    assert cfg.matched_repository == "PROD_DOCBASE"


def test_ambiguous_docbase_match_is_treated_as_production(tmp_path: Path):
    path = _config_file(tmp_path, {"Dev": {"production": False}, "DEV": {"production": False}})
    cfg = Config.load({"DCTM_DOCBASE": "dev", "DCTM_CONFIG": path})
    assert cfg.grounding_blocked
    assert "ambiguous" in cfg.production_reason


def test_positively_classified_non_production_unlocks_grounding(tmp_path: Path):
    path = _config_file(tmp_path, {"TEST_DOCBASE": {"production": False}})
    cfg = Config.load({
        "DCTM_REST_URL": "https://dctm-test.example.com/dctm-rest",
        "DCTM_DOCBASE": "TEST_DOCBASE",
        "DCTM_CONFIG": path,
    })
    assert not cfg.production and not cfg.grounding_blocked
    assert cfg.matched_repository == "TEST_DOCBASE"


def test_allow_production_is_the_only_override(tmp_path: Path):
    path = _config_file(tmp_path, {"PROD": {"production": True}})
    env = {"DCTM_DOCBASE": "PROD", "DCTM_CONFIG": path}
    assert Config.load(env).grounding_blocked
    assert not Config.load({**env, "DCTM_ALLOW_PRODUCTION": "true"}).grounding_blocked


# ------------------------------------------------------------------------ interlock messages

def test_interlock_message_carries_the_reason(tmp_path: Path):
    cfg = Config.load({"DCTM_DOCBASE": "DEV"})
    message = policy.require_non_production_error(cfg, "dql_measure")
    assert message and "dql_measure" in message and cfg.production_reason in message
    assert "[HEURISTIC]" in message, "the agent must be told how to report the limitation"


def test_interlock_permits_a_classified_non_production_repository(tmp_path: Path):
    path = _config_file(tmp_path, {"DEV": {"production": False}})
    cfg = Config.load({"DCTM_DOCBASE": "DEV", "DCTM_CONFIG": path})
    assert policy.require_non_production_error(cfg, "dql_measure") is None


# ----------------------------------------------------------------------------- backend gating

def test_explicit_rest_false_is_not_overridden_by_a_url(tmp_path: Path):
    path = _config_file(tmp_path, {"DEV": {"production": False}}, backends={"rest": False})
    cfg = Config.load({"DCTM_REST_URL": "https://x", "DCTM_DOCBASE": "DEV", "DCTM_CONFIG": path})
    assert cfg.backends["rest"] is False, "an explicit opt-out is a decision, not a default"


def test_rest_requires_a_url_even_when_permitted(tmp_path: Path):
    path = _config_file(tmp_path, {"DEV": {"production": False}}, backends={"rest": True})
    cfg = Config.load({"DCTM_DOCBASE": "DEV", "DCTM_CONFIG": path})
    assert cfg.backends["rest"] is False


def test_rest_is_live_when_permitted_and_reachable(tmp_path: Path):
    path = _config_file(tmp_path, {"DEV": {"production": False}}, backends={"rest": True})
    cfg = Config.load({"DCTM_REST_URL": "https://x", "DCTM_DOCBASE": "DEV", "DCTM_CONFIG": path})
    assert cfg.backends["rest"] is True


def test_password_is_not_in_the_repr():
    cfg = Config.load({"DCTM_PASSWORD": "hunter2"})
    assert "hunter2" not in repr(cfg)


# ---------------------------------------------------------------- shipped example config sanity

def test_example_config_classifies_every_repository():
    """Every repository in the shipped example must declare production explicitly."""
    example = json.loads(
        (ROOT / "mcp" / "dctm-dql-mcp" / "dctm-mcp.config.example.json").read_text(encoding="utf-8")
    )
    for name, repo in example["repositories"].items():
        assert "production" in repo, f"{name} does not declare a production flag"
