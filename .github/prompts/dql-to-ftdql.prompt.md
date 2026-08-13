---
name: dql-to-ftdql
description: Decide whether a query belongs in xPlore full-text search, and rewrite it to FTDQL form if so.
argument-hint: Paste the DQL statement with text/content predicates
agent: dql-optimizer
tools: ['read', 'dctm_repo_profile', 'dql_validate', 'dql_generated_sql', 'dctm_type_schema']
---

# Should this be a full-text query?

```
${input:dql:Paste the DQL statement}
```

---

## Decision, first

Work through this and state the answer plainly before writing any rewrite.

**Route to xPlore when the predicate is:**
- a match against document **content**
- a substring/word match on text metadata that otherwise needs a leading wildcard (DQL-002)
- relevance-ranked or scored
- linguistic — stemming, thesaurus, fuzzy, phrase

**Keep in the RDBMS when the predicate is:**
- exact match or range on an indexed structured attribute
- a join or existence test against another type
- required to be **transactionally consistent with a just-committed change**

That last point is decisive and is the delta developers most often miss: **the full-text index is
asynchronous.** A document saved a moment ago may not be findable yet. If the use case is
"user saves, then immediately searches and must see it", full text is the wrong answer regardless of
how slow the `LIKE` is. Say this explicitly whenever you route a predicate to xPlore.

## FTDQL qualification

Routing only happens if the statement meets the Content Server's FTDQL qualification rules, which
are strict and **version-specific** — broadly a single type in `FROM`, a supported predicate and
operator set, and constrained ordering. A statement that narrowly fails **falls back to the RDBMS
silently**, which is worse than not trying: the developer believes they are using full text while a
table scan runs.

So:
1. Call `dctm_repo_profile` for the Content Server and xPlore versions.
2. Check the statement against the qualification rules **for that version** — if you cannot verify
   the rules, say so rather than asserting qualification.
3. Prefer `ENABLE(TRY_FTDQL_FIRST)` over `ENABLE(FTDQL)` unless qualification is confirmed, so the
   fallback is intentional rather than accidental.
4. **Verify actual routing** with `dql_generated_sql` — an FTDQL-routed query does not produce the
   same RDBMS SQL. Assumption is not verification.

## Output

1. **Decision** — full text / stay in RDBMS / split (structured predicates in DQL, text predicate in
   full text). Give the reason in one sentence.
2. **Rewrite**, if applicable — runnable, bounded, with `score` projected and ordered where relevance
   matters.
3. **Qualification assessment** — which rules it meets, which are unverified, and whether you used
   `FTDQL` or `TRY_FTDQL_FIRST` and why.
4. **Semantic delta** — mandatory. At minimum: linguistic vs literal matching, asynchronous index
   consistency, and score-ordering stability.
5. **Verification step** — the exact check the developer should run to confirm routing actually
   happened.
6. **If staying in the RDBMS** — what to do instead (sargable predicate, index, bounded result set).
