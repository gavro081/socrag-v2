# Document ingestion, modes, feedback, and evaluation baseline

**Who / when:** Andrej, 2026-12-18 · **Branch:** `main`

## Done
- **KB drift cleanup & new docs (live in dev S3/KB):** Pulled `cenovnik-finki-2024-25-2.md` into `rag/documents/`, deleted 4 duplicate `staff-*` objects from S3, added `zakon-osnovanje-finki.md`, synced KB (7 clean docs), and added `doc_type: administrative` to all 7 repo docs.
- **CLI & web document ingestion:** Added `scripts/prepare_docs.py` (text-only `.pdf`/`.pptx`/`.txt`/`.md` with Haiku metadata drafting from first 3 pages/slides and Cyrillic slug transliteration). Upgraded `rag/docs_lambda/handler.py`, `rag/frontend/upload.html`, `infra/rag_kb_stack.py`, and `infra/rag_app_stack.py` to support `.md`/`.txt`/`.pdf`/`.pptx` uploads, auto-drafted metadata, automatic Bedrock KB `StartIngestionJob`, and authenticated presigned downloads (`GET /api/docs/download` for `originals/staff-*`).
- **Administrative & Study helper modes:** Added filterable `doc_type` to `markdown_metadata.py`, mode toggle in `rag/frontend/index.html`, mode validation/forwarding in `rag/chat_lambda/handler.py`, and `HELPER_SYSTEM_PROMPT` + Bedrock KB filtering in `rag/agent/agent.py` (plus `ФИНКИ` full-name search fallback and English-safe `_script_reminder`).
- **Answer & source-relevance feedback:** Added `POST /api/conversations/{id}/turns/{turn_id}/feedback`, `dynamodb:UpdateItem` on `Messages`, and persisted 👍/👎 + **Right sources? Yes / No** controls in `rag/frontend/index.html`.
- **Evaluation & local browser preview:** Expanded `rag/eval/questions.json` to 25 questions, upgraded `scripts/eval_retrieval.py` (MRR, latency, citation hit rate, `--local-answers`, `--save`), and added `scripts/dev_server.py` for zero-deploy local browser testing.
- **Docs & team update:** Added `docs/artifacts/2026-12-18-andrej-update.md` and updated `docs/decisions.md` and `CLAUDE.md`.

## State now
- All **32 unit tests** pass (`python -m unittest discover -s tests`).
- Local retrieval baseline (25 questions): `hit@1 17/22 (77.3%)`, `hit@5 20/22 (90.9%)`, `MRR 0.841`, `0` empty retrievals.
- Local 5-question agent sample (Haiku 4.5): `0/5` errors, `4/5` citation hits, `5.44 s` avg latency.
- **Not deployed to `dev` yet:** `RagKbStack-dev`, `RagAppStack-dev`, and the `doc_type: administrative` metadata sync for the 7 repo docs are ready to deploy.

## Next / open
- Sync `rag/documents/` (`python scripts/kb_upload.py`) and deploy `cdk deploy RagKbStack-dev RagAppStack-dev` (Docker running, tell team first), then upload lecture-slide PDFs via `/upload.html` in `educational` mode to test Study helper + presigned downloads live.
- **Blocked — Luna model:** `global.openai.gpt-5.6-luna` and `global.openai.gpt-6-luna` both returned `AccessDeniedException: not available for this account` across `eu-north-1`, `eu-west-1`, and `us-east-1`. Check with Filip / AWS; sticking to English + Haiku 4.5 until resolved.
- Run full 25-question `--answers --save` eval and complete `manual_score` grading for the report.

## Watch out
- `DocsFunction` bundles pure-Python `pypdf==7.4.1` and parses `.pptx` with stdlib `zipfile` + `xml.etree.ElementTree` to avoid macOS C-extension incompatibilities on `linux/arm64` Lambda.
- PDF quiz slides that mark answers only with bold text lose bold formatting in plain-text extraction.
