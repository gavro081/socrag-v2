# Faculty documents

Prepare one UTF-8 Markdown file per document. Both the [repository uploader](../../scripts/kb_upload.py)
and [Docs Lambda](../docs_lambda/handler.py) generate the adjacent `.md.metadata.json`
file in S3 automatically.

## Citation header

Put the title and official source URL in a leading HTML comment. Replace the
example URL with the faculty's original document.

```markdown
<!-- title: Exam regulations | authority_url: https://example.org/exam-regulations -->

# Article 1

Document text goes here.
```

Separate fields with ` | `. The [shared parser](../docs_lambda/markdown_metadata.py)
maps `authority_url` to `source_url` and also accepts `document_date`,
`current_status`, `last_verified` and `assistant_note`. Without a title, the
filename stem becomes the title. Without a source URL, the citation has no link.
The header is removed before indexing. Keep the document's chapters and articles
as Markdown headings in the body.

## Upload options

- **Repository files** go directly in this folder. The CLI reads top-level
  `*.md` files except `README.md`. The `staff-` prefix is reserved. Run
  `python scripts/kb_upload.py --dry-run` from the repository root to inspect
  the extracted metadata locally.
- **Staff uploads** use the [upload page](../../README.md#staff-document-uploads)
  for a single document or a ZIP with up to three files. The shared processor
  saves Markdown and metadata under `documents/staff-`. The workflow requests
  one sync after the batch finishes when at least one file was saved safely
  and no writes need recovery.
