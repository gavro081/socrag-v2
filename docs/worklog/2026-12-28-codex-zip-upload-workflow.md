# Staff ZIP uploads with Step Functions

**Who / when:** Codex, 2026-12-28 · **Branch:** main

## Done
- Wired the [staff page](../../rag/frontend/upload.html) to authenticated batch
  creation and owner-only progress routes. One signed S3 PUT stages a ZIP.
  The page resumes polling on reload in the same tab.
- Added [CDK resources](../../infra/zip_workflow.py) for UploadJobs, an
  EventBridge trigger, starter and Standard workflow. The Inline Map runs
  sequentially. Safe partial batches sync once. An uncertain write blocks sync.
  The batch UUID names the execution and serves as the Bedrock idempotency token.
- Verified all 42 mocked Python tests and Chrome checks at 1280px and 375px.
  Synthesized both stacks locally and inspected the workflow, IAM and CORS.

## State now
- Local changes only. No live AWS tests or deployment. The standalone preview
  server handles single files only. See the [design](../zip-uploads-step-functions.md).

## Next / open
- After approval, deploy both stacks together from up-to-date main. Check a
  mixed educational ZIP, a rejected file and an invalid archive. Compare job
  IDs with Step Functions and Bedrock in eu-north-1. Verify citations and original
  downloads. Avoid concurrent CLI syncs while checking the shared data source.
