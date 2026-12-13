# Conversation history API, sidebar and staff uploads

**Who / when:** Codex, 2026-12-13

## Done

- Built on [DynamoDB chat persistence](2026-12-12-codex-chat-persistence.md)
  with three authenticated routes in [Chat Lambda](../../rag/chat_lambda/handler.py).
  Renamed the route handler to `_handle_conversation_routes` and added GET and
  DELETE forwarding to the [local proxy](../../scripts/frontend_local.py).
  - `GET /api/conversations` lists the user's chats by most recent activity.
  - `GET /api/conversations/{id}` returns the summary, messages and citations.
    The frontend passes `next_cursor` as `cursor` until it is null.
  - `DELETE /api/conversations/{id}` locks the chat, deletes messages in batches
    and removes the summary. Missing and foreign chats both return 404.
- Added a desktop sidebar and mobile history menu to [the chat page](../../rag/frontend/index.html).
  Users can start a chat, reopen saved transcripts, retry messages and
  confirm deletions. Reloading restores the selected chat. Drafts and delayed replies stay
  with their original chat when switching within a tab.
- Moved staff uploads to [upload.html](../../rag/frontend/upload.html), linked from the
  header. Staff can check the filename before uploading, retry a failed upload and
  return to the selected chat. Both pages share `shared.css` and `session.js`.
- All 15 Python tests passed, including ownership, pagination, interrupted deletion
  and late replies. Checked the synthesized CDK routes, permissions, CloudFront
  behavior and local proxy forwarding.
- Ran `node tests/chat_sidebar.cjs` with mocked OAuth and API responses in Chrome
  at 1280px and 375px. Inspected both layouts and verified chat switching, upload
  access, validation, retry and return to chat.
- Added context restoration after session expiry across
  [Chat Lambda](../../rag/chat_lambda/handler.py) and [the agent](../../rag/agent/agent.py).
  Lambda supplies up to six recent completed pairs, capped at 12,000 characters.
  A fresh session restores those messages. A warm session keeps its own history
  unless its last turn differs from the saved one. Citations use current results.
- All 17 Python tests passed with the pinned Strands SDK and simulated AWS calls.
  Tested a Macedonian follow-up with and without session state, citation updates,
  conversation isolation, history limits and retry after a lost reply. Both
  browser sizes passed again.
- Replaced the [December 11 presigned upload flow](2026-12-11-codex-staff-uploads.md).
  The browser sends `filename` and complete UTF-8 Markdown `content` (up to 1 MiB)
  in one authenticated `POST /api/docs/uploads`. [Docs Lambda](../../rag/docs_lambda/handler.py)
  checks staff membership, validates the file, extracts citation metadata and
  writes both objects. Removed browser PUT access through S3 CORS. A conditional
  S3 lock serializes replacements per filename. Storage errors trigger rollback.
- Updated the [upload guide](../../README.md#staff-markdown-uploads) and
  [document instructions](../../rag/documents/README.md) to describe the single request.
- The upload change passed 19 mocked Python tests covering lost responses, rollback
  and interruption. Chrome checks passed at 1280px and 375px. Checked synthesized
  IAM and CORS settings.

## State now

- Started a local preview at `http://127.0.0.1:8010/` with simulated staff access,
  conversations and uploads. No deployment, live upload or AWS changes.

## Next / open

- Agree on retention before storing real chats. After an approved deployment,
  check follow-up quality, citations and latency on the live model after expiry.
- Deploy the upload page and API together. Test a new file and a correction,
  manually sync Bedrock and verify the citation. ZIP support is deferred.

## Watch out

- Retry the same DELETE after interrupted cleanup. Deletion covers DynamoDB records only.
- The S3 writes are separate. Avoid syncing during uploads or while recovery is pending.
- If a lock persists, confirm the invocation has ended in Docs Lambda logs. With team
  approval, inspect `upload-locks/staff-<filename>` and the two matching objects under
  `documents/`. A plain owner ID means writes had not started. A JSON lock contains
  the previous pair. If the new pair is incomplete, restore each `previous` entry by
  base64-decoding its Body and preserving ContentType, removing keys whose entry is null.
  Verify both objects before deleting that lock and retrying the upload.
