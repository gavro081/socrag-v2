# Shared document processor and local ZIP extraction

**Who / when:** Codex, 2026-12-28 · **Branch:** main

## Done
- Moved document validation, extraction, metadata and storage into
  [process_document](../../rag/docs_lambda/document_processor.py).
  The authenticated HTTP handler still starts sync after a successful single upload.
- Included PDF/PPTX originals in filename locking and rollback. Updated CDK
  bundling, prefix-scoped ListBucket permission and local preview imports.
- Added [ZIP validation and extraction](../../rag/docs_lambda/zip_extractor.py).
  Mixed Markdown, TXT and PPTX worked in memory with mocked S3 and no sync.
- All 36 Python tests passed with temporary dependencies and UTF-8 output.
  Synthesized CDK locally and checked the packaged Docs Lambda imports.

## Next / open
- ZIP extraction is local library code. The [workflow](../zip-uploads-step-functions.md),
  staged upload, job tracking and browser ZIP support remain to be connected.
  No live AWS changes.
