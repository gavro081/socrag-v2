# SocRAG v2

RAG chat assistant that answers FINKI students' questions from the faculty's official
documents (mostly Macedonian Cyrillic). AWS CDK (Python), region **eu-north-1**.

This is a small research project, not a product: it ends with benchmarks and will never go to
production. Keep the setup simple and don't add production concerns (prod stages, HA, scaling).

## Layout

- `app.py`: CDK entry. Builds the one shared `dev` environment, plus a teammate's sandbox with `-c sandbox=<name>`.
- `infra/rag_kb_stack.py`: documents bucket, S3 Vectors index, Bedrock Knowledge Base (Titan V2, hierarchical chunking).
- `infra/rag_app_stack.py`: AgentCore Runtime agent, Chat and Docs Lambdas, DynamoDB chat history, HTTP API (Cognito JWT, throttled), CloudFront, Cognito with Google.
- `infra/cert_stack.py`: us-east-1 ACM certificate for dev.timski.gavro.cc.
- `infra/sandbox_stack.py` + `infra/sandboxes/<name>.py`: personal sandbox stacks (start from `_template.py`).
- `rag/agent/`: Strands agent (container, linux/arm64) with one tool that searches the Knowledge Base.
- `rag/chat_lambda/`, `rag/auth/allowlist.py` (Cognito pre sign-up trigger), `rag/frontend/` (chat and upload pages, shared CSS and session helpers, no build).
- `rag/docs_lambda/`: staff-only `POST /api/docs/uploads` receives single files. `POST /api/docs/batches` signs a ZIP PUT to S3. Signed-in users fetch 5-minute presigned links for PDF/PPTX originals via `GET /api/docs/download`.
- `infra/zip_workflow.py`: EventBridge starts a named Standard workflow through `batches.start`. The Map processes up to three documents using `zip_tasks.py` and the shared document processor. Only the post-Map sync task requests batch ingestion. See [staff uploads](README.md#staff-document-uploads) for limits and recovery.
- `rag/documents/`: source documents; each starts with a `<!-- title: ... | authority_url: ... | doc_type: administrative|educational -->` header that `scripts/kb_upload.py` turns into metadata. Use `scripts/prepare_docs.py` to convert local `.pdf`/`.pptx`/`.txt`/`.md` files with drafted metadata.
- `rag/eval/questions.json` + `scripts/eval_retrieval.py`: 25 test questions and retrieval/answer evaluation (`--answers`, `--local-answers`, `--save`).
- `scripts/agent_local.py`, `scripts/frontend_local.py`, `scripts/dev_server.py`: run the agent, frontend against `dev`, or full local browser preview (`http://127.0.0.1:8787`, no live S3/DynamoDB writes).
- `docs/worklog/`: session reports and handoffs; `docs/artifacts/`: sources of published claude.ai pages.
- `docs/decisions.md`: open questions for the team to decide, and what was decided. Add to it when a choice comes up that the team should make together.

## Commands

```bash
source .venv/bin/activate              # requirements include boto3[crt], needed for `aws login` credentials
python scripts/agent_local.py "question"   # agent on your machine, shared KB (needs rag/agent/requirements.txt)
python scripts/frontend_local.py           # frontend on localhost:8000, sign-in and API from dev
python scripts/eval_retrieval.py [--answers]
cdk deploy --all                           # dev (Docker must be running); -c model=<id>, -c stub=true
cdk deploy Sandbox-<name> -c sandbox=<name>
python scripts/kb_upload.py                # upload documents + sync the shared Knowledge Base
```

## Current state

- `dev` is deployed at https://dev.timski.gavro.cc (the only custom domain so far) with real answers.
- Bedrock works in eu-north-1, but Haiku 4.5 is limited to 10 requests/minute.
- Default model: `eu.anthropic.claude-haiku-4-5-20251001-v1:0` (Haiku 5.5 is not available to the account).
- The latest details are in `docs/worklog/`.

## Environments

- There is one shared environment, `dev` (Knowledge Base, agent runtime, API, site, Cognito, domain).
  Never add per-developer copies of it: extra Cognito pools, domains and Knowledge Bases are what we avoid.
- Agent, prompt and frontend changes are tried locally with the scripts above, then go to `main`
  and are deployed to `dev`.
- Resources only one teammate needs go in their sandbox stack, which reads the shared values
  from `self.shared` and must not change the `dev` stacks. Chunking/embedding experiments use a
  temporary second Knowledge Base there.

## Work log

`docs/worklog/` holds short reports from each working session, by every team member.
- At the start of a session, read `docs/worklog/README.md` and the newest 3–5 entries.
- At the end of a session that changed something (code, AWS, documents, a decision), add an
  entry following `docs/worklog/README.md`. Keep it short, and never edit someone else's entry.

## Handoffs

When work has to be continued later (it is blocked, waiting on someone, or stopped halfway),
write a handoff in `docs/worklog/handoffs/<topic>.md`: where things stand, the exact next steps
and commands, and how to check they worked. Mention it in that session's work log entry.
- Before starting work, check `docs/worklog/handoffs/` for one that covers it.
- Delete a handoff as soon as its steps are done (or no longer apply), in the same change
  that finishes them, and say so in that session's work log entry. Anything still open
  goes into the work log entry, not into a leftover handoff.

## Artifacts

`docs/artifacts/` holds the source of pages we publish as claude.ai artifacts (explainers and
overviews for the team). `docs/artifacts/README.md` lists each file with its artifact link.
- Don't open the artifact files on your own: they are long and would flood your context. If one
  looks relevant, name it and ask before reading it. Reading `docs/artifacts/README.md` is fine.
- When an artifact is updated, edit its file here and republish the same artifact, so the repo and
  the link stay in step. Only the artifact's owner can republish it; otherwise ask them.
- At the end of a working session, after writing the work log entry, suggest a team update
  artifact covering what is new and what changed. Before writing it, ask the developer whether
  there is anything they want included. By default it covers: what changed and why, a short
  explanation of any AWS services that were added or changed, new limits or quotas, where to look
  (console region, CloudWatch logs), and what is still open. `team-overview.html` is the model
  for style and depth. Save the source in `docs/artifacts/` and add it to the README there.

## How we work

- Commits and pull requests carry **no Claude co-author or "Generated with Claude" lines**.
- We push straight to `main`. Open a pull request only when the teammate wants someone else on
  the team to review the change.
- **Always ask before pushing to `main`, and before changing anything live**: `cdk deploy`,
  `scripts/kb_upload.py`, or creating, changing or deleting AWS resources by hand.
- For bigger features, suggest a review by an independent agent: one given just enough context
  to understand the change (the diff and what it is for), not the prior conversation.
- We don't use tickets. A bug you notice that is unrelated to the current work can be fixed in
  the same commit and push; mention it in the commit message and the work log.

## Access

- Everyone on the team has admin access to the AWS account, so anything in the console is
  visible to everyone. Check the region (eu-north-1; the certificate is in us-east-1).
- Anyone may file an AWS quota increase request, but confirm it with Filip first.
- Only Filip has access to Cloudflare (DNS for `gavro.cc`, records added by hand; CDK can't
  manage them) and to the Google OAuth client. Anything that needs either goes through Filip.

## Rules

- Never put secrets or email addresses in code. They live in AWS, created by hand:
  - Secrets Manager `socrag/google-oauth`: Google OAuth client `{client_id, client_secret}`.
  - SSM StringList `/socrag/allowed-emails`: allowlisted emails / `@domains` for sign-in.
- Deploy `dev` only from an up-to-date `main`; a sandbox from any branch.
- `cdk.out/` is build output, git-ignored and safe to delete.
- `skills/aws-emulator/` is a local AWS emulator for SDK tests; it doesn't cover Bedrock, Lambda or IAM.
