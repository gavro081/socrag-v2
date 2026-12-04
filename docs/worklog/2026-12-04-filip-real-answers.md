# Bedrock unblocked, real answers on dev

**Who / when:** Filip (with Claude), 2026-12-04 · **Branch:** main

## Done
- AWS raised the Bedrock quotas in eu-north-1 (new Support case); Haiku 4.5 is capped at **10 requests/min**.
- Synced the Knowledge Base and deployed `dev` with real answers (now the default; `-c stub=true` for stub mode).
- Agent ([rag/agent/agent.py](../../rag/agent/agent.py)): always searches first; Latin questions get
  Latin answers; shows only the sources it used; one question at a time per chat. Reviewed by a
  second agent before deploying.
  - Stray Cyrillic letters in a mostly-Latin answer are converted to Latin in code. Stray Latin
    letters in Cyrillic answers are only logged: look-alikes (p for р) and transliterations
    (p for п) can't be told apart reliably.
- Macedonian translation of the table in `rag/documents/grading-scale-finki.md` (marked as ours).
- Added the work log (now `docs/worklog/`) and the work log / handoff rules in `CLAUDE.md`; deleted `rag/APPROVALS_HANDOFF.md`
  (all done; its open items are in the 2026-12-03 entry).
- Compared Haiku 4.5 and Sonnet 4.6 locally; started `docs/decisions.md` (which model, open).
- **One shared environment** (decided, see `docs/decisions.md`): `app.py` only builds `dev`;
  per-developer envs are gone, and so is `--env` in `kb_upload.py` / `eval_retrieval.py`.
  - New `scripts/agent_local.py` (agent on your machine against the dev KB) and
    `scripts/frontend_local.py` (site on localhost:8000, sign-in and API from dev).
  - Cognito allows `http://localhost:8000/` as a callback (deployed; full Google sign-in on localhost not tried yet).
  - Sandbox stacks for personal extra resources: `infra/sandboxes/<name>.py`, `-c sandbox=<name>`.
  - Also fixed: `eval_retrieval.py --answers` now waits 20 s between questions (quota).
- CLAUDE.md: the project is research only, never production.

## State now
- Eval: 17/18 answerable questions right (q17 wrong), q19–q21 correctly "not in the documents",
  4–10 s per answer. Latin questions got Latin answers 7/9 times (q12 English, q21 Cyrillic).

## Next / open
- Ask AWS for more than 10 requests/min on Haiku before the benchmarks or a wider test.
- q17 (must the internship company be a partner) claims "no", which the documents don't say.
- The Latin reminder's "in the language of this question" made q12 answer in English.
- Latin answers drift into Serbian/Croatian ("Prema", "dana") and mix "sh"/"š".

## Watch out
- Bedrock quotas are per region; trying a new region applies the same 0 limits there.
- Service Quotas rejects requests below the AWS default, so a quota stuck at 0 needs a Support case.
- After a deploy, an open chat keeps the old agent version until its session ends (~15 min idle).
  Sign out and back in to get a fresh session on the new version.
- Agent logs: CloudWatch eu-north-1, `/aws/bedrock-agentcore/runtimes/socrag_agent_dev-…-DEFAULT`.
