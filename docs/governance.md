# Governance — the Documentum Query Guild

A rule catalogue with no owner decays into either noise that developers suppress reflexively, or
dogma that no longer matches the platform. This document defines who keeps it honest.

---

## The guild

Two to four people, standing:

| Role | Brings |
|---|---|
| Documentum platform architect | Type model, Content Server behaviour, version awareness |
| Senior application developer | What the rules cost in practice; developer credibility |
| DBA | Plan reality, index economics, statistics policy |
| (Optional) D2 configurator | Configuration-generated query surface |

**Time commitment:** ~4 hours/week during Phases 0–3, ~2 hours/month thereafter. Underfunding this is
the most common way capabilities like this quietly die.

## What the guild owns

1. **The rule catalogue** — `tools/rules.yaml` and `docs/dql-antipatterns.md`. Additions, severity
   changes, retirements.
2. **Environment facts** — `.github/instructions/repo-facts.instructions.md` per environment, kept
   current across Content Server upgrades.
3. **Adjudication** — `major` findings in review, and suppression requests.
4. **The calibration corpus** — growth, curation, and the quarterly accuracy report.
5. **The approved list** for `ENABLE(UNCOMMITTED_READ)` and for vendor passthrough hints.
6. **The feedback loop** — triaging false positives and rejected suggestions into catalogue changes.

---

## Change control

### Rule changes

Pull request to this repository. Requires:

- The rule in `tools/rules.yaml` **and** the entry in `docs/dql-antipatterns.md`, in the same PR.
- A test case in `tests/test_dql_lint.py`: fires on the anti-pattern, silent on the corrected form.
- At least three calibration-corpus examples where it fires correctly.
- A false-positive assessment against the whole corpus.
- Two guild approvals.

Released with semantic versioning: **major** for a severity increase to `blocker` or a rule
retirement, **minor** for a new rule, **patch** for detection or wording fixes.

### Severity increases

A promotion to `blocker` requires a **two-week `major`-only grace period** first. Announce it, let
teams clear existing violations, then promote. Blocking unrelated work with a newly-strict rule is
how a capability loses its welcome, and that goodwill is hard to recover.

### Suppressions

`dql-lint:disable` with a mandatory reason. Suppressions are:

- listed in every CI run summary, so they cannot accumulate unseen;
- reviewed quarterly by the guild;
- a signal about the rule. **Three or more suppressions of the same rule with similar reasoning means
  the rule is wrong, not the developers.** Fix the rule.

---

## Quarterly review

1. **Suppression audit** — which rules are being suppressed, and why.
2. **False-positive review** — issues logged since last quarter; adjust detection.
3. **Corpus accuracy** — run instructions, prompts and agents against the calibration corpus;
   report the agreement rate with expert answers.
4. **Platform drift** — has anything changed? Content Server upgrade, RDBMS upgrade, D2 version,
   new custom types, xPlore reconfiguration. Update `repo-facts.instructions.md`.
5. **Copilot surface drift** — customization file formats evolve (for example `.chatmode.md` →
   `.agent.md`). Verify the pack against current documentation; migration is mechanical because the
   content is portable Markdown, but it does need doing.
6. **Metrics report** to the sponsor.

---

## After a Content Server or RDBMS upgrade

A standing checklist, because upgrades change plan behaviour and hint semantics:

- [ ] Update `repo-facts.instructions.md` with the new versions.
- [ ] Re-run the calibration corpus and compare measurements against the previous baseline.
- [ ] Re-verify every hint in `docs/dql-hints.md` against the new DQL Reference.
- [ ] Re-verify FTDQL qualification rules — these change between versions.
- [ ] Review every committed hint whose expiry date has passed, and every hint whose rationale
      referenced the old optimizer behaviour.
- [ ] Confirm the `dm_UpdateStats` job survived the upgrade and is still scheduled. It frequently
      does not.

---

## The feedback loop

Every rejected suggestion and every false positive is logged as an issue against the catalogue,
labelled `dql-feedback`.

This is not administrative overhead — it is the mechanism by which the asset improves. A capability
that cannot learn from being wrong becomes something developers work around rather than with, and by
the time that shows up in the metrics it is usually too late to fix cheaply.

Two questions in every retrospective:

1. Which rule wasted the most developer time this quarter?
2. Which defect reached production that a rule should have caught?

---

## Escalation

| Situation | Path |
|---|---|
| Disagreement on a rewrite | Guild reviews; DBA has the final say on anything touching physical schema |
| A rule blocking urgent delivery | Time-boxed suppression with a reason and a follow-up issue — never a silent bypass |
| Suspected agent error causing a defect | Immediate issue, corpus entry added, root cause traced to the instruction or rule that permitted it |
| Request to run measurement against production | Guild + platform owner; default is no. The interlock is enforced in code, and overriding it requires documented, time-boxed approval |
