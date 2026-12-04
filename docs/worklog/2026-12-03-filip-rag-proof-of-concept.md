# RAG proof of concept on dev.timski.gavro.cc

**Who / when:** Filip (with Claude), 2026-12-03 · **Branch / env:** main, dev · **Commits:** eda3d3a, e2f4633

## Done
- Replaced the HelloStack demo with the first SocRAG app (see `README.md` for the layout):
  - `RagKbStack`: documents bucket, S3 Vectors index, Bedrock Knowledge Base (Titan V2, hierarchical chunking);
  - `RagAppStack`: Strands agent on AgentCore Runtime with one Knowledge Base search tool, Chat
    Lambda, throttled HTTP API, frontend on CloudFront, Cognito sign-in with Google only;
  - `RagCertStack`: us-east-1 certificate for the custom domain (DNS on Cloudflare, by hand).
- Four FINKI documents in `rag/documents/`, 21 test questions in `rag/eval/questions.json`
  (Cyrillic and Latin script), plus `scripts/kb_upload.py` and `scripts/eval_retrieval.py`.
- Deployed `dev`; the full request path works, with the agent in stub mode (echoing questions).
- Added `CLAUDE.md`, and `AGENTS.md` pointing to it.

## State now
- Bedrock was blocked on the account: Titan V2 and Haiku 4.5 quotas at 0, Haiku 5.5 not
  available. A Support case was opened; the steps for after approval went into
  `rag/APPROVALS_HANDOFF.md` (deleted once done, on 2026-12-04, when the block was lifted).

## Next / open
- Review `rag/eval/questions.json` (written by Claude; expected answers in English).
- Add the FINKI FAQ to `rag/documents/` (current rules on exam attempts and credits for enrolment).
- Move the article titles in `pravilnik-studii-prv-vtor-ciklus-finki.md` under their `# Член` headings.

## Watch out
- Secrets and allowlisted emails live in AWS only, created by hand: Secrets Manager
  `socrag/google-oauth`, SSM `/socrag/allowed-emails`. Sign-in is limited to that list.
- The API is throttled to 2 requests/s for everyone together.
