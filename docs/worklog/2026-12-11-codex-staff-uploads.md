# Staff Markdown uploads

**Who / when:** Codex, 2026-12-11 · **Branch:** codex/markdown-uploads

## Done

- Added an Upload Markdown button for members of the Cognito `staff` group. The browser sends the filename, header comment and checksum to `POST /api/docs/uploads`.
- [Docs Lambda](../../rag/docs_lambda/handler.py) checks staff membership, writes the citation metadata and returns a five-minute presigned URL. The browser uploads the Markdown directly to S3 using that URL.
- Staff files go under `documents/staff-<filename>` in the existing bucket. Uploading a correction with the same filename replaces the previous copy. The [repository uploader](../../scripts/kb_upload.py) now preserves those files and their metadata during cleanup.

## Next / open

- After deployment, add a test uploader to the staff group and sign in again. Upload a Markdown document with a known passage and official source URL.
- Sync the documents data source in Bedrock. As an ordinary signed-in reader, ask about the passage and check that the citation opens the URL from the Markdown header.

## Watch out

- Older copies of `kb_upload.py` can delete staff files. Use the updated script before accepting uploads.
- Lambda writes metadata before the browser uploads the body. If a correction fails during upload, retry the same file before syncing the Knowledge Base.
