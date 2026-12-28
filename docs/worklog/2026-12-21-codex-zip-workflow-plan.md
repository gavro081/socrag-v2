# ZIP uploads with Step Functions

**Who / when:** Codex, 2026-12-21 · **Branch:** main

## Done
- Wrote the [implementation plan](../zip-uploads-step-functions.md)
  for small mixed-format archives with a shared document type. A Standard
  workflow collects Inline Map results before deciding whether to sync.
- Replaced the phased exercise with an end-to-end design. Removed the
  temporary CDK demo, its stack wiring, fixture and tests. Only documentation
  remains. No deployment or live AWS changes.

## Next / open
- The ZIP workflow is proposed. It would sync saved files after every file
  has an outcome, unless a write is uncertain. Single-file uploads still use
  the existing implementation.
