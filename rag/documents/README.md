# Sample documents

The administrative documents the proof of concept answers from, such as exam and
midterm rules or internship rules. Everything in this folder except this README
is uploaded to the Knowledge Base bucket.

For each document, add the Markdown file and a metadata file next to it with the
same name plus `.metadata.json`:

```
exam-rules.md
exam-rules.md.metadata.json
```

```json
{
  "metadataAttributes": {
    "title": "Rules for exams and midterms",
    "category": "exams",
    "academic_year": "2026/2027",
    "source_url": "https://..."
  }
}
```

- Use Markdown headings for the document's own structure (chapters, articles), so
  chunks follow the rules instead of cutting them in half.
- `category` is one word, lowercase: `exams`, `internships`, ...
- `academic_year` is the year the rules apply to.
- `source_url` is where students can read the original.
