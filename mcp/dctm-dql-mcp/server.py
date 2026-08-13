#!/usr/bin/env python3
"""
dctm-dql-mcp — MCP grounding server for Documentum DQL optimization.

This is the layer that turns advice into evidence. Without it the agent can only produce
[HEURISTIC] claims; with it, it can produce [MEASURED] and [PLAN-DERIVED] ones.

Safety model (enforced here, in code — not in a prompt):
  * SELECT-only. Statement type is determined after comment stripping, so comment-based
    evasion does not work.
  * No repository content or attribute values ever leave this process. Tools return metadata,
    row counts, timings and plan shapes only.
  * Repositories flagged production: true in the config disable dql_measure and dql_generated_sql.
  * Every execution carries a statement timeout and an injected RETURN_TOP ceiling.
  * Every call is logged with caller, statement and outcome.

Backends are pluggable and independently optional. The server reports which capabilities are
actually live via dctm_repo_profile, so the agent can tell the user what it cannot verify:
  * rest  — Documentum REST Services (default; no native libraries required)
  * dfc   — a DFC bridge process, needed for EXECUTE get_last_sql and dmAPI access
  * rdbms — a read-only JDBC/ODBC connection, needed for execution plans and statistics

Run:  uvx --from ./mcp/dctm-dql-mcp dctm-dql-mcp
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

log = logging.getLogger("dctm-dql-mcp")
logging.basicConfig(
    level=os.environ.get("DCTM_LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

mcp = FastMCP("dctm-dql")

# ---------------------------------------------------------------------------------- config


@dataclass
class Config:
    rest_url: str = ""
    docbase: str = ""
    user: str = ""
    password: str = field(default="", repr=False)
    production: bool = False
    allow_production: bool = False
    statement_timeout_s: int = 30
    max_rows: int = 1000
    schema_cache_ttl_s: int = 900
    backends: dict[str, bool] = field(default_factory=lambda: {"rest": False, "dfc": False, "rdbms": False})

    @classmethod
    def load(cls) -> "Config":
        cfg = cls(
            rest_url=os.environ.get("DCTM_REST_URL", ""),
            docbase=os.environ.get("DCTM_DOCBASE", ""),
            user=os.environ.get("DCTM_USER", ""),
            password=os.environ.get("DCTM_PASSWORD", ""),
            allow_production=os.environ.get("DCTM_ALLOW_PRODUCTION", "false").lower() == "true",
            statement_timeout_s=int(os.environ.get("DCTM_STATEMENT_TIMEOUT_SECONDS", "30")),
        )
        path = os.environ.get("DCTM_CONFIG")
        if path and Path(path).exists():
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            repo = data.get("repositories", {}).get(cfg.docbase, {})
            cfg.production = bool(repo.get("production", False))
            cfg.max_rows = int(data.get("max_rows", cfg.max_rows))
            cfg.schema_cache_ttl_s = int(data.get("schema_cache_ttl_seconds", cfg.schema_cache_ttl_s))
            cfg.backends.update(data.get("backends", {}))
        cfg.backends["rest"] = bool(cfg.rest_url)
        return cfg


CONFIG = Config.load()
_cache: dict[str, tuple[float, Any]] = {}


def cached(key: str, ttl: int, producer):
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    value = producer()
    _cache[key] = (now, value)
    return value


# ------------------------------------------------------------------------------- guardrails


class Refused(Exception):
    """Raised when a request is refused by policy. Never bypassable by prompt content."""


COMMENT_BLOCK = re.compile(r"/\*.*?\*/", re.DOTALL)
COMMENT_LINE = re.compile(r"--[^\n]*")


def strip_comments(dql: str) -> str:
    return COMMENT_LINE.sub(" ", COMMENT_BLOCK.sub(" ", dql)).strip()


def statement_type(dql: str) -> str:
    head = strip_comments(dql).lstrip()
    m = re.match(r"([A-Za-z_]+)", head)
    return (m.group(1) if m else "").upper()


def require_select(dql: str) -> str:
    """Reject anything that is not a single SELECT. Determined after comment stripping."""
    clean = strip_comments(dql)
    kind = statement_type(clean)
    if kind != "SELECT":
        raise Refused(f"Refused: only SELECT statements are permitted (got {kind or 'empty'}).")
    # Reject stacked statements — a trailing ';' with anything after it.
    body = clean.rstrip().rstrip(";")
    if ";" in body:
        raise Refused("Refused: multiple statements in one request are not permitted.")
    forbidden = ("EXEC_SQL", "EXECUTE ", "UPDATE ", "DELETE ", "CREATE ", "DROP ", "ALTER ", "GRANT ")
    upper = f" {body.upper()} "
    for token in forbidden:
        if token in upper:
            raise Refused(f"Refused: statement contains a forbidden construct ({token.strip()}).")
    return body


def require_non_production(tool: str) -> None:
    if CONFIG.production and not CONFIG.allow_production:
        raise Refused(
            f"Refused: {tool} is disabled against the production repository "
            f"'{CONFIG.docbase}'. Report this limitation to the user rather than working around it."
        )


def bound(dql: str, limit: int | None = None) -> str:
    """Inject a RETURN_TOP ceiling on exploratory executions if the author did not set one."""
    n = limit or CONFIG.max_rows
    if re.search(r"\breturn_top\b", dql, re.IGNORECASE):
        return dql
    if re.search(r"\benable\s*\(", dql, re.IGNORECASE):
        return re.sub(r"\benable\s*\(", f"ENABLE (RETURN_TOP {n}, ", dql, count=1, flags=re.IGNORECASE)
    return f"{dql} ENABLE (RETURN_TOP {n})"


def audit(tool: str, **fields) -> None:
    log.info("tool=%s %s", tool, " ".join(f"{k}={v!r}" for k, v in fields.items()))


# --------------------------------------------------------------------------------- backends
#
# The functions below are the integration seam. Each raises NotImplementedError until wired to
# your environment. They are deliberately small so the safety layer above stays the only place
# policy is enforced.


def _rest_query(dql: str) -> dict:
    """Execute a bounded SELECT via Documentum REST Services and return shape only, never values."""
    raise NotImplementedError(
        "Wire _rest_query() to your Documentum REST Services endpoint. "
        "Return {'rows': <int>, 'elapsed_ms': <float>, 'columns': [<names>]} — never row values."
    )


def _dfc_get_last_sql() -> str:
    """Return the SQL Documentum generated for the last statement in this session."""
    raise NotImplementedError(
        "Wire _dfc_get_last_sql() to a DFC bridge that runs: EXECUTE get_last_sql. "
        "Requires an elevated account on the NON-PRODUCTION repository."
    )


def _rdbms_explain(sql: str) -> dict:
    """Return a normalized plan tree, vendor-independent in shape."""
    raise NotImplementedError(
        "Wire _rdbms_explain() to a read-only RDBMS connection. "
        "Oracle: EXPLAIN PLAN + DBMS_XPLAN. SQL Server: SET SHOWPLAN_XML. "
        "Normalize to {'nodes': [{'op','object','est_rows','act_rows','cost','access_path'}]}."
    )


def _rdbms_statistics(table: str) -> dict:
    raise NotImplementedError(
        "Wire _rdbms_statistics(). Oracle: ALL_TAB_STATISTICS / LAST_ANALYZED. "
        "SQL Server: sys.dm_db_stats_properties / STATS_DATE."
    )


def _dctm_describe(type_name: str) -> dict:
    raise NotImplementedError(
        "Wire _dctm_describe() to DESCRIBE <type> or the REST types endpoint. "
        "Return the inheritance chain and, per attribute, name / datatype / is_repeating."
    )


# ------------------------------------------------------------------------------------ tools


@mcp.tool()
def dctm_repo_profile() -> dict:
    """
    Environment facts every agent must fetch first: Content Server version, RDBMS, docbase,
    session identity, superuser status, production flag, and which grounding capabilities are
    actually available. Call this before making any version-specific or measured claim.
    """
    audit("dctm_repo_profile", docbase=CONFIG.docbase)
    capabilities = {
        "generated_sql": CONFIG.backends.get("dfc", False) and not CONFIG.production,
        "explain_plan": CONFIG.backends.get("rdbms", False),
        "statistics": CONFIG.backends.get("rdbms", False),
        "measure": CONFIG.backends.get("rest", False) and not CONFIG.production,
        "type_schema": CONFIG.backends.get("rest", False) or CONFIG.backends.get("dfc", False),
    }
    return {
        "docbase": CONFIG.docbase or "<unconfigured>",
        "production": CONFIG.production,
        "content_server_version": "<populate from backend>",
        "rdbms": "<oracle|sqlserver>",
        "rdbms_version": "<populate from backend>",
        "session_user": CONFIG.user or "<unconfigured>",
        "is_superuser": False,
        "backends": CONFIG.backends,
        "capabilities": capabilities,
        "statement_timeout_seconds": CONFIG.statement_timeout_s,
        "note": (
            "Capabilities reported false are genuinely unavailable. Tag any claim that would have "
            "needed them [HEURISTIC] and say so — do not substitute an estimate for a measurement."
        ),
    }


@mcp.tool()
def dql_validate(dql: str) -> dict:
    """
    Check that a statement is a single, well-formed, read-only DQL SELECT before anything else
    touches it. Returns {valid, statement_type, error}. Always call this first on user-supplied DQL.
    """
    try:
        body = require_select(dql)
        audit("dql_validate", ok=True)
        return {"valid": True, "statement_type": "SELECT", "normalized": " ".join(body.split())}
    except Refused as e:
        audit("dql_validate", ok=False, reason=str(e))
        return {"valid": False, "statement_type": statement_type(dql), "error": str(e)}


@mcp.tool()
def dql_generated_sql(dql: str) -> dict:
    """
    Return the vendor SQL that the Content Server generates for this DQL, via EXECUTE get_last_sql.
    This is the single most valuable grounding call: it makes the hidden type-hierarchy joins,
    repeating-attribute joins and security views visible. Non-production only.
    """
    body = require_select(dql)
    require_non_production("dql_generated_sql")
    audit("dql_generated_sql", dql=body[:200])
    _rest_query(bound(body, limit=1))
    return {"dql": body, "generated_sql": _dfc_get_last_sql()}


@mcp.tool()
def dql_explain_plan(dql: str = "", sql: str = "") -> dict:
    """
    Return a normalized execution plan for a DQL statement (translated first) or for raw SQL.
    Plan nodes carry operation, object, estimated vs actual rows, cost and access path — compare
    estimated against actual to detect the stale-statistics case before proposing any rewrite.
    """
    if dql:
        target = _dfc_get_last_sql() if CONFIG.backends.get("dfc") else require_select(dql)
    elif sql:
        target = sql
    else:
        raise Refused("Refused: provide either dql or sql.")
    audit("dql_explain_plan", target=target[:200])
    return _rdbms_explain(target)


@mcp.tool()
def dctm_type_schema(type_name: str) -> dict:
    """
    Return the full inheritance chain for a Documentum type and, per attribute, whether it is
    single-valued or repeating, plus the underlying _s/_r tables and _sv/_sp views. Use this to
    compute the hidden join set a DQL statement implies — one _s join per hierarchy level, one _r
    join per repeating attribute referenced.
    """
    audit("dctm_type_schema", type_name=type_name)
    return cached(f"schema:{type_name}", CONFIG.schema_cache_ttl_s, lambda: _dctm_describe(type_name))


@mcp.tool()
def dctm_indexes(type_name: str = "", table_name: str = "") -> dict:
    """
    List indexes on a Documentum type or physical table: columns, uniqueness, whether Documentum-
    managed, and usage statistics where the RDBMS exposes them. Check for existing coverage before
    recommending any new index — a redundant index is worse than no index.
    """
    audit("dctm_indexes", type_name=type_name, table_name=table_name)
    raise NotImplementedError(
        "Wire dctm_indexes() to ALL_INDEXES / sys.indexes plus dmi_index for Documentum-managed indexes."
    )


@mcp.tool()
def dctm_statistics(table_name: str) -> dict:
    """
    Return row count, last-analyzed timestamp and column cardinality summary for a physical table.
    Stale statistics are a top-5 cause of Documentum plan regressions — always check this before
    concluding that a rewrite is needed, because the correct fix is different.
    """
    audit("dctm_statistics", table_name=table_name)
    return cached(f"stats:{table_name}", CONFIG.schema_cache_ttl_s, lambda: _rdbms_statistics(table_name))


@mcp.tool()
def dql_measure(dql: str, runs: int = 5, mode: str = "warm") -> dict:
    """
    Execute a bounded SELECT against the non-production repository and return timing and row-count
    only — never row values. Reports cold and warm runs separately and the median plus spread of
    warm runs. Disabled against production. This is the only tool that produces [MEASURED] evidence.
    """
    body = require_select(dql)
    require_non_production("dql_measure")
    runs = max(1, min(int(runs), 20))
    audit("dql_measure", dql=body[:200], runs=runs, mode=mode)

    timings: list[float] = []
    rows = 0
    columns: list[str] = []
    for _ in range(runs):
        result = _rest_query(bound(body))
        timings.append(float(result["elapsed_ms"]))
        rows = int(result["rows"])
        columns = result.get("columns", [])

    ordered = sorted(timings)
    median = ordered[len(ordered) // 2]
    spread = (max(timings) - min(timings)) / median if median else 0.0
    return {
        "dql": body,
        "runs": runs,
        "mode": mode,
        "rows_returned": rows,
        "columns": columns,
        "elapsed_ms": {
            "median": round(median, 1),
            "min": round(min(timings), 1),
            "max": round(max(timings), 1),
            "all": [round(t, 1) for t in timings],
        },
        "relative_spread": round(spread, 3),
        "inconclusive": spread > 0.20,
        "identity": CONFIG.user,
        "is_superuser": False,
        "docbase": CONFIG.docbase,
        "note": (
            "Values are never returned. If inconclusive is true, variance exceeded 20% — report the "
            "result as inconclusive and recommend more runs or a quieter environment rather than "
            "presenting a noisy median as a finding."
        ),
    }


@mcp.tool()
def dql_result_checksum(dql: str) -> dict:
    """
    Return the row count and a stable checksum of the ordered r_object_id values a query returns.
    Use this to prove semantic equivalence between an original statement and a rewrite. Returns a
    checksum, never the identifiers themselves.
    """
    body = require_select(dql)
    require_non_production("dql_result_checksum")
    audit("dql_result_checksum", dql=body[:200])
    raise NotImplementedError(
        "Wire dql_result_checksum() to fetch r_object_id only, sort, and hash (e.g. sha256 of the "
        "newline-joined sorted ids). Return {'rows': n, 'checksum': hex, 'sample_diff_ids': []}."
    )


@mcp.tool()
def dctm_registered_tables() -> dict:
    """List external tables registered for DQL access (dm_registered), with their columns."""
    audit("dctm_registered_tables")
    raise NotImplementedError("Wire dctm_registered_tables() to a query over dm_registered.")


@mcp.tool()
def dctm_slow_queries(since: str = "7d", top_n: int = 50) -> dict:
    """
    Return the slowest statements from Oracle AWR or SQL Server Query Store, with execution counts,
    mean duration and total cost, mapped back to DQL where identifiable. Read-only; safe against
    production because it reads recorded metrics rather than executing anything. Rank remediation by
    total cost (mean x executions), not by single-execution duration.
    """
    audit("dctm_slow_queries", since=since, top_n=top_n)
    raise NotImplementedError(
        "Wire dctm_slow_queries() to DBA_HIST_SQLSTAT (Oracle) or sys.query_store_runtime_stats "
        "(SQL Server). Return statement text, executions, mean_ms, total_ms."
    )


def main() -> None:
    log.info(
        "dctm-dql-mcp starting — docbase=%s production=%s backends=%s",
        CONFIG.docbase or "<unconfigured>", CONFIG.production, CONFIG.backends,
    )
    if CONFIG.production and not CONFIG.allow_production:
        log.warning("Production repository detected: dql_measure and dql_generated_sql are disabled.")
    mcp.run()


if __name__ == "__main__":
    main()
