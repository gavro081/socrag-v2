# From one ZIP to one Knowledge Base sync

**SocRAG · 28 December 2026 · Implemented locally, pending live verification**

Follow the numbered steps down the left. The right side shows browser polling
and alternate outcomes. Step Functions starts at **4**. The arrow from **10**
back to **9** checks Bedrock again without reprocessing any files.

[Open the full-size workflow diagram](2026-12-28-zip-upload-workflow.svg)

![Complete ZIP upload flow from staff authorization through the sequential Map, sync decision, Bedrock wait loop and failure paths](2026-12-28-zip-upload-workflow.svg)

### Trace the example

The staff member selects **Educational** once for all three files. The scanned
PDF has no extractable text. The presentation and Markdown file both save.
The Map returns `[rejected, saved, saved]`. After indexing, the workflow reaches
`BatchComplete` and the page shows `PARTIAL_SUCCESS`.

| Follow the diagram | Where to look in the code |
| --- | --- |
| 1–3 · Upload and trigger | [Browser](../../rag/frontend/upload.html) → [Docs Lambda and starter](../../rag/docs_lambda/batches.py) |
| 4–8 · Extract, process, decide | [State transitions](../../infra/zip_workflow.py) · [Extractor and worker](../../rag/docs_lambda/zip_tasks.py) · [Shared processor](../../rag/docs_lambda/document_processor.py) |
| 9–11 · Start or check ingestion | [Sync Lambda](../../rag/docs_lambda/zip_tasks.py) · [Status API](../../rag/docs_lambda/batches.py) |

Selected service errors retry up to three times after 2, 4 and 8 seconds.
The workflow has a 45-minute timeout. [Implementation work log](../worklog/2026-12-28-codex-zip-upload-workflow.md)
