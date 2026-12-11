# Staff Markdown uploads

Staff select one UTF-8 Markdown file in SocRAG. Its leading HTML comment supplies the citation metadata. The browser uploads the body to the existing S3 bucket under `documents/`. A maintainer starts a Bedrock sync. Once indexed, the document is available to every signed-in reader.

Complete the checkpoints in order. Tick each box once its pass criteria have been verified.

### [ ] 1. Protect staff uploads from CLI cleanup

Reserve the top-level filename prefix `staff-` for browser uploads. Update [the uploader](../../scripts/kb_upload.py) to preserve these objects and their metadata during cleanup. Reject local Markdown filenames using this prefix before writing to S3.

**Pass when** a test bucket fixture contains a current repo file, a deleted repo file and a staff file, each with metadata. Running the CLI preserves the current and staff pairs and removes the deleted pair. A reserved local filename fails before any writes.

### [ ] 2. Authorize staff and prepare citation metadata

Add a Cognito `staff` group and a JWT-protected `POST /api/docs/uploads` route backed by Docs Lambda. Check the verified group claim on the server. The request carries the original filename, leading comment and base64 SHA-256 checksum of the Markdown body. Limit filenames to plain Markdown filenames and validate the checksum format.

Share the CLI’s metadata mapping with Docs Lambda. Preserve the Cyrillic title, map `authority_url` to `source_url`, retain recognized values such as `current_status` and `last_verified`, and omit placeholders such as `unresolved`. Use the filename stem when the title is absent.

**Pass when** an anonymous request receives 401, a signed-in nonstaff request receives 403, and a staff request with the doctoral-studies header produces the same attributes as the CLI. Verify the filename fallback with a headerless file.

### [ ] 3. Upload one Markdown file from the browser

Add a staff-only file picker to the existing frontend. Split off the leading comment, reject a non-Markdown file or an empty body, and compute the checksum over the exact UTF-8 bytes the browser will send. Call the Docs route using the existing sign-in token.

Docs Lambda chooses a key such as `documents/staff-<digest>-pravilnik.md` using the filename, body checksum and normalized metadata. Write the Bedrock sidecar at `<key>.metadata.json`, then return a five-minute presigned PUT URL and its required headers. Grant the Lambda write access to the reserved keys and configure bucket CORS for the deployed and local frontend origins. The browser sends the body directly to S3.

**Pass when** the stored body starts with the document content and the adjacent JSON holds its citation metadata. Show “Uploaded. Awaiting Knowledge Base sync.” only after S3 confirms the PUT. Interrupt the transfer and retry the same file. The retry must reuse the same keys and finish with one document and one sidecar.

### [ ] 4. Verify manual sync and a student-visible citation

After approval for the shared dev rollout, assign a designated uploader to `staff` and refresh their sign-in. Upload a Markdown document with a distinctive passage and a known official HTTPS source. Run the updated CLI cleanup check before enabling uploads for other staff. In the Bedrock console, select the existing `documents` data source and press **Sync**.

**Pass when** sync completes successfully, an ordinary signed-in user can retrieve the passage in chat, and the citation shows the header title and opens its exact official URL. Record the test document, question and observed citation in the work log.
