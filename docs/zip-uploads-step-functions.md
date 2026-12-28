# ZIP uploads with AWS Step Functions

**Implemented locally, pending deployment** — Staff upload one ZIP containing up to three
MD, TXT, PDF or PPTX files. They choose Administrative or Educational once
for the archive. Each file keeps its own title and citation. The browser can
close after S3 accepts the upload. One Standard workflow processes the batch
and requests at most one new Knowledge Base ingestion job after all files finish.

Follow the code from the [page](../rag/frontend/upload.html) through the
[batch API and starter](../rag/docs_lambda/batches.py) to the
[state machine](../infra/zip_workflow.py) and [Lambda tasks](../rag/docs_lambda/zip_tasks.py).
The status API checks the recorded execution if it stops unexpectedly.

## End-to-end flow

```mermaid
flowchart TD
    UI[Staff upload page] -->|Create batch| API[Docs Lambda via API Gateway]
    API -->|Store owner and settings| Jobs[(DynamoDB UploadJobs)]
    API -->|Return batch ID and signed URL| UI
    UI -->|One PUT| ZIP[S3 staging]
    ZIP -->|Object created| EB[EventBridge]
    EB --> Starter[Starter Lambda]
    Starter -->|Named execution| Extract
    subgraph Workflow[Step Functions Standard]
        Extract[Validate and extract archive] --> Map[Inline Map over files]
        Map --> Summary[Summarize all results]
        Summary --> Choice{Safe to sync?}
        Choice -->|Uncertain write| Recovery[Needs recovery]
        Choice -->|Nothing saved| Failed[Failed]
        Choice -->|Saved files| Start[Start ingestion]
        Start -->|Busy| Backoff[Wait and retry]
        Backoff --> Start
        Start -->|Job ID| Wait[Wait]
        Wait --> Poll[Check ingestion status]
        Poll -->|Running| Wait
        Poll -->|Terminal| Finish[Record final outcome]
    end
    Map -->|One invocation per file| Worker[Document Processor Lambda]
    Worker -->|Save Markdown, metadata and originals| Bucket[S3 documents and originals]
    Worker -->|Record file result| Jobs
    Finish --> Jobs
    UI -->|Poll batch status| API
```

The browser transfers the archive directly to S3. Step Functions coordinates
the work after transfer. Its **Inline Map** runs the same worker for each file
and collects the results before advancing. This removes the need for SQS,
a completion counter or a worker that guesses whether it finished last.

## Upload page and API

Extend [upload.html](../rag/frontend/upload.html) with ZIP selection. Show one
document type and one automatic metadata toggle. Hide the single-file title
and source URL fields for ZIPs. Explain that matching staff filenames replace
existing uploads. Keep the existing single-file submission path.

| Request | Contract |
| --- | --- |
| `POST /api/docs/batches` | Accept `filename`, `size_bytes`, `checksum_sha256`, `doc_type` and `auto_metadata`. Return `batch_id`, a five-minute presigned PUT URL and required headers. |
| `PUT` to the signed URL | Send the ZIP bytes once with the signed checksum and `If-None-Match: *`. The URL grants access to one generated staging key. |
| `GET /api/docs/batches/{id}` | Return batch state, file outcomes, safe error messages and ingestion status. Only the staff member who created the batch can read it. |
| `POST /api/docs/uploads` | Continue accepting one document through the existing authenticated API. |

Use the Cognito JWT authorizer on both new API routes. In [Docs Lambda](../rag/docs_lambda/handler.py),
verify staff membership, derive ownership from `sub`, validate the shared settings
and generate a UUID. Return 404 for missing or foreign batches. Persist the job
before signing. Never send Cognito tokens to S3 or store signed URLs in job records.

Store the batch ID in session storage. Poll the status endpoint every five seconds
with backoff on HTTP 429. Resume on reload and stop on a terminal state. Show
individual errors separately from indexing progress. If the PUT response is lost,
check the existing job before creating another batch.

## Storage and execution identity

Use the existing private documents bucket. Only `documents/` is indexed.

| Key | Purpose |
| --- | --- |
| `staging/{batch_id}/archive.zip` | Original ZIP |
| `processing/{batch_id}/{file_id}/{filename}` | Extracted input for one worker |
| `documents/staff-{stem}.md` and adjacent `.metadata.json` | Searchable text and metadata |
| `originals/staff-{filename}` | Original PDF or PPTX for authenticated downloads |
| `upload-locks/staff-{stem}.md` | Existing replacement lock and recovery data |

Use one on-demand DynamoDB `UploadJobs` item per batch, keyed by `batch_id`.
Store owner, expected key, size and checksum, settings, timestamps, execution ARN,
status, a map of up to three file results and the ingestion job ID. Use conditional
updates to prevent retries from replacing a terminal result. Keep file bytes and
extracted text out of DynamoDB and workflow history. Proposed expiration is one
day for temporary S3 objects and seven days for job records. Keep live files and
recovery locks outside those rules.

Enable S3 events in [RagKbStack](../infra/rag_kb_stack.py). In
[RagAppStack](../infra/rag_app_stack.py), route only object creation for
`staging/*/archive.zip` through EventBridge to a starter Lambda. Verify the bucket,
job, key, size and checksum. Start a Standard execution named with the batch UUID
and stable input containing only `batch_id`. Repeated notifications use the same
name and input. Treat an already-started batch as a duplicate. Record startup
failures and surface expired uploads instead of polling indefinitely.

## State machine definition

Define the workflow in `infra/zip_workflow.py` using Python CDK. All real work
runs in **Task** states. **Choice** selects a path. **Wait** pauses the execution
between requests without keeping a Lambda running.

### ExtractArchive · Task

Load the job and read the ZIP from S3. Before publishing any final document,
inspect the entire manifest and stream each accepted entry to the temporary
processing prefix. Proposed limits are 16 MiB compressed, 15 MiB expanded,
three documents maximum, 1 MiB per MD and 5 MiB per TXT, PDF or PPTX.
Check actual decompressed sizes while reading. Reject empty or corrupt archives,
encryption, nested archives, unsafe paths, links and unsupported files. Ignore
directory entries and common OS metadata. Flatten paths and reject collisions
after conversion, including `intro.pdf` and `intro.md` in the same ZIP.

The extractor returns a small manifest. For example, the following two files
belong to the same Educational batch.

```json
{
  "batch_id": "87c3aa2a-e535-4091-a2b8-21744dd9a187",
  "doc_type": "educational",
  "auto_metadata": true,
  "files": [
    {"id": "01", "key": "processing/87c3aa2a-e535-4091-a2b8-21744dd9a187/01/intro.pdf"},
    {"id": "02", "key": "processing/87c3aa2a-e535-4091-a2b8-21744dd9a187/02/joins.pptx"}
  ]
}
```

### ProcessFiles · Inline Map

Read `$.files` with `ItemsPath`. Use `ItemSelector` to combine the current item
(`$$.Map.Item.Value`) with the batch ID, document type and metadata flag. Set
`MaxConcurrency: 1` for small batches. Retry temporary throttling with bounded
backoff since the model quota is shared. Save the ordered results in `$.results`
using `ResultPath` so the original batch data remains available.

Each iteration calls a worker Lambda with a dedicated internal entry point.
Extract `process_document()` from the current upload handler and package the
shared module, metadata parser and pypdf in both Lambda bundles. The function
validates and extracts text, preserves Markdown headers, optionally drafts
metadata and applies the selected type last. It returns a result without
starting ingestion. The single-file handler still requests its own sync.

Extend the existing lock and rollback logic to cover PDF/PPTX originals together
with text and metadata. The current handler can otherwise report success with
a broken download link. Record each result by batch and file ID before returning.
On retry reuse a recorded result. For an interrupted write, verify ownership
and saved object identities before proceeding. Preserve recovery information
if uncertain and never overwrite a newer correction during replay.

Handle errors **inside each iteration**. Retry only transient failures. Convert
a rejected document or confirmed rollback into a file result so remaining
iterations can finish. A timeout with unknown write status requires recovery.
Avoid retrying the entire Map.

### SummarizeResults · Pass and SafeToSync · Choice

Summarize the collected results at `$.summary`. Apply the following rules in
order. The first match wins.

| Condition | Action | Batch outcome |
| --- | --- | --- |
| Invalid archive or extraction failure | Stop before the Map | Failed |
| Any uncertain write or failed rollback | Skip ingestion and preserve the lock | Needs recovery |
| No files saved | Skip ingestion | Failed |
| Some saved and others safely rejected | Start one ingestion job | Partial success if indexing succeeds |
| All files saved | Start one ingestion job | Complete if indexing succeeds |

For example, a scanned PDF with no text can be rejected while two valid files
are saved. The workflow starts one sync after all three results arrive. If the
PDF instead has an unresolved storage error, the workflow requests no sync.

### StartOrCheckSync · Task, WaitForBedrock · Wait and SyncStatus · Choice

Reuse the Bedrock start and status calls in a dedicated sync Lambda. Only this
task in the batch workflow may start ingestion. The worker has no sync permission.

- Check for an existing ingestion job ID before starting. If present, resume polling.
- Use the same hyphenated batch UUID as Bedrock `clientToken` on every start
  attempt. Persist the returned job ID immediately. A retry after a lost response
  uses the same token to avoid creating a second job.
- If another sync is busy, wait 15 seconds and retry the start. That earlier job
  may have missed newly uploaded documents. Bound both waiting and polling,
  initially to 30 minutes total.
- Poll the recorded job using Wait → CheckIngestion → Choice. Inspect terminal
  status and failed-document counts. Record failed or uncertain indexing separately
  from upload failures. Keep the job ID on timeout and resume status checks without
  starting a replacement job. Never replay the Map to retry a status check.
- Route unexpected errors to a terminal status update. Handle execution-level
  timeouts or aborts through a status reconciliation check on the batch endpoint.

**Guarantee boundary** — The batch starts at most one new job after processing.
Bedrock syncs the shared data source. An unrelated single upload, another batch
or the CLI can start a sync that sees files already written by this batch.
Preventing all early visibility would require coordinating every sync entry point.

## Integration and acceptance checks

- Configure bucket CORS for signed PUTs from the dev and localhost origins.
  Restrict the API signer to generated staging keys. Scope starter, extractor,
  worker and sync roles to their respective resources. Grant the state machine
  permission to invoke only its task Lambdas.
- Test both document types, mixed formats, per-file citations, corrupt archives,
  duplicate output names, unauthorized access and recovery of failed originals.
  Confirm single-file uploads and authenticated downloads still work.
- Simulate duplicate S3 notifications, worker retries, busy ingestion, lost start
  responses, failed indexing and browser reloads. Assert the number of distinct
  ingestion jobs and that no start occurs before the last file result.
- Inspect synthesized IAM, CORS, event filters and state transitions. Run Python
  tests and desktop/mobile browser tests. Update the upload guide and project
  guidance when the feature is implemented.
- After an approved deployment from up-to-date main, trace a mixed batch in
  Step Functions in eu-north-1. Compare Map output with the batch status,
  verify the Bedrock job ID and test citations in the selected chat mode.

## AWS references

- [Inline Map and iteration failure behavior](https://docs.aws.amazon.com/step-functions/latest/dg/state-map-inline.html)
- [Named Standard executions](https://docs.aws.amazon.com/step-functions/latest/apireference/API_StartExecution.html)
- [S3 event delivery](https://docs.aws.amazon.com/AmazonS3/latest/userguide/EventNotifications.html)
- [Bedrock ingestion idempotency](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_agent_StartIngestionJob.html)
- [Incremental data source sync](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-data-source-sync-ingest.html)
