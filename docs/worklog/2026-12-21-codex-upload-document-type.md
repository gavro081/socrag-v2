# Preserve the staff upload document type

**Who / when:** Codex, 2026-12-21 · **Branch:** `main`

## Done

- Updated [the upload form](../../rag/frontend/upload.html) to send the selected `doc_type` for both Administrative and Educational uploads. Docs Lambda already validates and stores both values.
- Exercised the frontend submit handler with a mocked API and confirmed both values are sent for all four supported file formats.

## State now

- The Python staff-upload suite requires `moto`, which is missing from the local virtual environment.
