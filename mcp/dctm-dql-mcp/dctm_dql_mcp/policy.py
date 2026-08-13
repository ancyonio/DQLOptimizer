#!/usr/bin/env python3
"""
policy.py — configuration and the safety layer for dctm-dql-mcp.

This module deliberately has **no MCP dependency**. Everything that decides whether a request is
allowed lives here, so it can be unit-tested directly (tests/test_mcp_policy.py) without standing
up a server. server.py holds the tool surface; this file holds the policy.

Two rules govern the design:

  * **Fail closed.** An unclassified repository is treated as production. A missing config file,
    an unset docbase, or a docbase that is not listed are all "we cannot prove this is safe",
    which is not the same as "it is safe".
  * **Never guess about literals.** Statement inspection runs against a *masked* copy in which
    the contents of string literals are neutralized but offsets are preserved. A query whose data
    happens to contain the word UPDATE is a normal query, not an attack.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

# --------------------------------------------------------------------------------- exceptions


class Refused(Exception):
    """Raised when a request is refused by policy. Never bypassable by prompt content."""


# ------------------------------------------------------------------------ statement inspection

COMMENT_BLOCK = re.compile(r"/\*.*?\*/", re.DOTALL)
COMMENT_LINE = re.compile(r"--[^\n]*")

# A DQL/SQL string literal: single-quoted, with '' as the escape for an embedded quote.
STRING_LITERAL = re.compile(r"'(?:[^']|'')*'")

# Statement keywords that may never appear in a read-only request. Matched on word boundaries
# against the masked statement, so `last_update` and 'Q3 UPDATE deck' are both unaffected.
FORBIDDEN_KEYWORDS = (
    "EXEC_SQL", "EXECUTE", "UPDATE", "DELETE", "INSERT", "CREATE",
    "DROP", "ALTER", "GRANT", "REVOKE", "TRUNCATE", "MERGE",
)
FORBIDDEN_RE = re.compile(r"\b(" + "|".join(FORBIDDEN_KEYWORDS) + r")\b", re.IGNORECASE)


def strip_comments(text: str) -> str:
    """Remove block and line comments so keyword checks cannot be evaded by commenting."""
    return COMMENT_LINE.sub(" ", COMMENT_BLOCK.sub(" ", text)).strip()


def mask_literals(text: str) -> str:
    """Neutralize the contents of string literals while preserving length and offsets.

    `WHERE object_name = 'Q3 UPDATE deck'` becomes `WHERE object_name = 'xxxxxxxxxxxxxxx'`, so
    keyword and statement-separator checks see the statement's structure and never its data.
    Offsets are preserved so a match found in the masked copy indexes correctly into the original.
    """
    return STRING_LITERAL.sub(lambda m: "'" + "x" * (len(m.group(0)) - 2) + "'", text)


def statement_type(text: str) -> str:
    """The leading keyword of a statement, determined after comments are stripped."""
    m = re.match(r"([A-Za-z_]+)", strip_comments(text).lstrip())
    return (m.group(1) if m else "").upper()


def _check_single_readonly(body: str, masked: str) -> None:
    """Shared checks: no stacked statements, no mutating keyword. `masked` must align with `body`."""
    if ";" in masked.rstrip().rstrip(";"):
        raise Refused("Refused: multiple statements in one request are not permitted.")
    hit = FORBIDDEN_RE.search(masked)
    if hit:
        raise Refused(
            f"Refused: statement contains a forbidden construct ({hit.group(1).upper()}). "
            "Only read-only SELECT statements are permitted."
        )


def require_select(dql: str) -> str:
    """Reject anything that is not a single, read-only DQL SELECT. Returns the cleaned statement.

    Checks run on a comment-stripped, literal-masked copy, so neither a comment nor a string value
    can smuggle a keyword past the gate — and, equally important, neither can trigger a false
    refusal of a legitimate query.
    """
    clean = strip_comments(dql)
    kind = statement_type(clean)
    if kind != "SELECT":
        raise Refused(f"Refused: only SELECT statements are permitted (got {kind or 'empty'}).")
    body = clean.rstrip().rstrip(";")
    _check_single_readonly(body, mask_literals(body))
    return body


def require_readonly_sql(sql: str) -> str:
    """Gate raw SQL handed to the plan tools. Must be a single SELECT (or a WITH..SELECT)."""
    clean = strip_comments(sql)
    kind = statement_type(clean)
    if kind not in ("SELECT", "WITH"):
        raise Refused(
            f"Refused: only read-only SELECT/WITH SQL may be explained (got {kind or 'empty'})."
        )
    body = clean.rstrip().rstrip(";")
    _check_single_readonly(body, mask_literals(body))
    return body


def bound(dql: str, limit: int) -> str:
    """Inject a RETURN_TOP ceiling on exploratory executions if the author did not set one.

    Detection runs on the masked copy so an ENABLE( or RETURN_TOP appearing inside a string
    literal is not mistaken for a real hint clause.
    """
    masked = mask_literals(dql)
    if re.search(r"\breturn_top\b", masked, re.IGNORECASE):
        return dql
    m = re.search(r"\benable\s*\(", masked, re.IGNORECASE)
    if m:
        return f"{dql[:m.end()]}RETURN_TOP {limit}, {dql[m.end():]}"
    return f"{dql} ENABLE (RETURN_TOP {limit})"


# ------------------------------------------------------------------------------------- config


@dataclass
class Config:
    """Resolved server configuration.

    `production` defaults to True and is only lowered when a config file positively classifies the
    connected docbase as non-production. `production_reason` always explains the current value so
    the agent can tell the user *why* grounding is limited instead of silently losing capability.
    """

    rest_url: str = ""
    docbase: str = ""
    user: str = ""
    password: str = field(default="", repr=False)
    production: bool = True
    production_reason: str = "Repository has not been classified."
    matched_repository: str | None = None
    allow_production: bool = False
    statement_timeout_s: int = 30
    max_rows: int = 1000
    schema_cache_ttl_s: int = 900
    # A backend is live only if it is both permitted here and actually reachable.
    backends: dict[str, bool] = field(
        default_factory=lambda: {"rest": True, "dfc": False, "rdbms": False}
    )

    @property
    def grounding_blocked(self) -> bool:
        """True when execution-bearing tools must refuse."""
        return self.production and not self.allow_production

    @classmethod
    def load(cls, env: Mapping[str, str] | None = None) -> "Config":
        env = os.environ if env is None else env
        cfg = cls(
            rest_url=env.get("DCTM_REST_URL", ""),
            docbase=env.get("DCTM_DOCBASE", ""),
            user=env.get("DCTM_USER", ""),
            password=env.get("DCTM_PASSWORD", ""),
            allow_production=env.get("DCTM_ALLOW_PRODUCTION", "false").lower() == "true",
            statement_timeout_s=int(env.get("DCTM_STATEMENT_TIMEOUT_SECONDS", "30")),
        )
        data = cfg._load_config_file(env.get("DCTM_CONFIG", ""))
        if data is not None:
            cfg.max_rows = int(data.get("max_rows", cfg.max_rows))
            cfg.schema_cache_ttl_s = int(data.get("schema_cache_ttl_seconds", cfg.schema_cache_ttl_s))
            cfg.backends.update(data.get("backends", {}))
            cfg._classify(data.get("repositories", {}))
        # REST is live only when it is permitted by config AND a URL was supplied. An explicit
        # "rest": false in the config file is a decision, not a default to be overwritten.
        cfg.backends["rest"] = bool(cfg.backends.get("rest", True)) and bool(cfg.rest_url)
        return cfg

    def _load_config_file(self, path: str) -> dict | None:
        """Read the config file, or set the fail-closed reason and return None."""
        if not path:
            self.production_reason = (
                "DCTM_CONFIG is not set, so no repository classification is available. "
                "Treating the target as production."
            )
            return None
        if not Path(path).exists():
            self.production_reason = (
                f"DCTM_CONFIG points at {path}, which does not exist "
                "(copy dctm-mcp.config.example.json to dctm-mcp.config.json). "
                "Treating the target as production."
            )
            return None
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self.production_reason = (
                f"DCTM_CONFIG at {path} could not be read ({exc.__class__.__name__}). "
                "Treating the target as production."
            )
            return None

    def _classify(self, repositories: Mapping[str, dict]) -> None:
        """Resolve the production flag for the connected docbase. Anything unresolved stays True."""
        if not self.docbase:
            self.production_reason = (
                "DCTM_DOCBASE is not set, so the connected repository cannot be identified. "
                "Treating the target as production."
            )
            return
        # Docbase names are compared case-insensitively: a case mismatch between the environment
        # and the config file must not silently disable the interlock.
        matches = [name for name in repositories if name.lower() == self.docbase.lower()]
        if not matches:
            listed = ", ".join(sorted(repositories)) or "none"
            self.production_reason = (
                f"Docbase '{self.docbase}' is not listed in the config file (listed: {listed}). "
                "Treating the target as production."
            )
            return
        if len(matches) > 1:
            self.production_reason = (
                f"Docbase '{self.docbase}' matches {len(matches)} config entries "
                f"({', '.join(sorted(matches))}) and is therefore ambiguous. "
                "Treating the target as production."
            )
            return
        name = matches[0]
        # A listed repository that omits the flag is also unclassified.
        self.matched_repository = name
        self.production = bool(repositories[name].get("production", True))
        if "production" not in repositories[name]:
            self.production_reason = (
                f"Config entry '{name}' does not declare a production flag. "
                "Treating the target as production."
            )
        elif self.production:
            self.production_reason = f"Config entry '{name}' declares production: true."
        else:
            self.production_reason = f"Config entry '{name}' declares production: false."


# ---------------------------------------------------------------------------------- interlock


def require_non_production_error(config: Config, tool: str) -> str | None:
    """The refusal message for an execution-bearing tool, or None if it may proceed.

    Returned rather than raised so the interlock can be tested without a server, and so the
    reason for the refusal always travels with it — an agent that is told *why* grounding is
    unavailable can report the limitation instead of quietly downgrading its evidence.
    """
    if not config.grounding_blocked:
        return None
    target = config.docbase or "<unidentified repository>"
    return (
        f"Refused: {tool} is disabled against '{target}'. {config.production_reason} "
        "Report this limitation to the user and tag affected claims [HEURISTIC] rather than "
        "working around it."
    )
