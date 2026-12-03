# SocRAG v2

RAG chat assistant that answers FINKI students' questions from the faculty's official
documents (mostly Macedonian Cyrillic). AWS CDK (Python), region **eu-north-1**.

## Layout

- `app.py`: CDK entry. `ALLOWED_ENVS` (dev, filip, dimitar, andrej) and `DOMAINS` (custom domains per env).
- `infra/rag_kb_stack.py`: documents bucket, S3 Vectors index, Bedrock Knowledge Base (Titan V2, hierarchical chunking).
- `infra/rag_app_stack.py`: AgentCore Runtime agent, Chat Lambda, HTTP API (Cognito JWT, throttled), CloudFront, Cognito with Google.
- `infra/cert_stack.py`: us-east-1 ACM certificate for an env's custom domain.
- `rag/agent/`: Strands agent (container, linux/arm64) with one tool that searches the Knowledge Base.
- `rag/chat_lambda/`, `rag/auth/allowlist.py` (Cognito pre sign-up trigger), `rag/frontend/index.html` (single file, no build).
- `rag/documents/`: source documents; each starts with a `<!-- title: ... | authority_url: ... -->` header that `scripts/kb_upload.py` turns into metadata.
- `rag/eval/questions.json` + `scripts/eval_retrieval.py`: test questions and evaluation.

## Commands

```bash
source .venv/bin/activate              # requirements include boto3[crt], needed for `aws login` credentials
cdk deploy --all -c env=<env>          # Docker must be running; deploys RagCertStack (if domain), RagKbStack, RagAppStack
cdk deploy --all -c env=dev -c stub=false   # call the real model (default is stub mode)
python scripts/kb_upload.py --env <env>     # upload documents + sync the Knowledge Base
python scripts/eval_retrieval.py --env <env> [--answers]
```

## Current state

- `dev` is deployed at https://dev.timski.gavro.cc, with the agent in **stub mode** (echoes questions).
- Bedrock model access is **blocked on the AWS account** (all quotas 0, Titan throttled) while an
  AWS Support case is open. Check before assuming a model works. The steps for once it's lifted are in
  `rag/APPROVALS_HANDOFF.md`.
- Default model: `eu.anthropic.claude-haiku-4-5-20251001-v1:0` (Haiku 5.5 is not available to the account).

## Rules

- Never put secrets or email addresses in code. They live in AWS, created by hand:
  - Secrets Manager `socrag/google-oauth`: Google OAuth client `{client_id, client_secret}`.
  - SSM StringList `/socrag/allowed-emails`: allowlisted emails / `@domains` for sign-in.
- DNS for `gavro.cc` is on Cloudflare (DNS-only records, added by hand); CDK can't manage it.
- Deploy `dev` only from an up-to-date `main`; personal envs from your own branch.
- The `.gitignore` ignores every folder named `docs/` and `cdk.out/` (build output, safe to delete).
- `skills/aws-emulator/` is a local AWS emulator for SDK tests; it doesn't cover Bedrock, Lambda or IAM.
