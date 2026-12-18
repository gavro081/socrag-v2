# SocRAG v2 — Team Update (2026-12-18)

**Author:** Andrej · **Branch:** `main` · **Region:** `eu-north-1` · **Env:** `dev` (`https://dev.timski.gavro.cc`)

> **Deploy status:** All code changes are tested locally (**32/32 unit tests passing**, verified in local browser preview and 25-question retrieval eval), and the KB cleanup + `zakon-osnovanje-finki.md` are already live in S3/Bedrock KB. The new CDK changes (`RagKbStack-dev`, `RagAppStack-dev`) and `doc_type: administrative` metadata sync are ready to deploy once the team is notified.

## 1. Architecture Progress (Original Diagram vs. Implemented Now)

```mermaid
flowchart LR
    subgraph Ingestion["1. Document Ingestion (DONE)"]
        U["Staff / Developer<br/>PDF, PPTX, TXT, MD"] --> W["Web /upload.html<br/>or scripts/prepare_docs.py"]
        W --> EX["Text Extraction<br/>pypdf + stdlib PPTX XML<br/>(images out of scope)"]
        EX --> MD["Auto-Draft Metadata<br/>Haiku on first 3 pages/slides"]
        MD --> S3["S3 Private Bucket<br/>documents/*.md + .metadata.json<br/>originals/staff-* (PDF/PPTX)"]
        S3 --> KB["Bedrock KB Sync<br/>Auto-triggered StartIngestionJob<br/>S3 Vectors + Titan V2"]
    end

    subgraph Runtime["2. Chat & Modes (DONE)"]
        ST["Student Browser<br/>Administrative | Study helper"] --> API["HTTP API + Cognito JWT"]
        API --> CL["Chat Lambda + DynamoDB<br/>History + Feedback"]
        CL --> AC["AgentCore Runtime<br/>Strands Agent + Haiku 4.5"]
        AC -->|"Filter: doc_type"| KB
        ST -->|"Click source chip"| DL["GET /api/docs/download<br/>5-min S3 Presigned URL"]
        DL --> S3
    end

    subgraph Eval["3. Feedback & Evaluation (DONE)"]
        ST -->|"👍/👎 + Right sources?"| FB["POST .../turns/{id}/feedback<br/>Saved on assistant row"]
        EV["scripts/eval_retrieval.py<br/>25 questions, hit@1, hit@5, MRR"] --> KB
        EV --> AC
    end
```

### Checklist against the original architecture plan

| Architecture piece | Status | What was built |
|---|---|---|
| **Document ingestion (CLI + Web)** | **Done** | `scripts/prepare_docs.py` + upgraded `upload.html` / `DocsFunction` supporting `.md`, `.txt`, `.pdf`, `.pptx`, auto-drafted metadata from first 3 pages/slides, and automatic Bedrock KB `StartIngestionJob`. |
| **Clickable private source downloads** | **Done** | Uploaded `.pdf`/`.pptx` originals saved under `originals/staff-*` in the private S3 bucket; `GET /api/docs/download` returns a 5-min presigned URL for any signed-in student/staff user. |
| **Document & assistant modes** | **Done** | `doc_type` (`administrative` vs. `educational`) metadata filter + **Administrative** vs. **Study helper** toggle in chat UI, API, and Strands agent. |
| **User feedback & source annotation** | **Done** | 👍/👎 answer rating + **Right sources? Yes / No** buttons on every assistant reply, persisted on the assistant row in DynamoDB `Messages`. |
| **Simple RAG evaluation** | **Done** | Expanded `rag/eval/questions.json` to 25 questions; `scripts/eval_retrieval.py` reports `hit@1`, `hit@5`, `MRR`, latency, citation hit rate, and saves JSON + Markdown reports. |
| **Local browser preview** | **Done** | `scripts/dev_server.py` runs the real frontend + local agent + dry-run uploads on `http://127.0.0.1:8787` with zero AWS writes. |
| **Switch to Luna model** | **Blocked** | `global.openai.gpt-5.6-luna` and `global.openai.gpt-6-luna` both returned `AccessDeniedException: not available for this account` in `eu-north-1`, `eu-west-1`, and `us-east-1`. |
| **Slide images / diagrams (OCR/Textract)** | **Cut (out of scope)** | Text-only extraction by team agreement; diagram-only slides are skipped cleanly. |
| **Full RAGAS / multi-hop / graph eval** | **Cut (simplified)** | Replaced the complex multi-framework evaluation planner with lightweight, reportable retrieval + answer metrics in `scripts/eval_retrieval.py`. |

## 2. What Changed

- **Document ingestion & KB cleanup:** Pulled `cenovnik-finki-2024-25-2.md` into `rag/documents/`, removed 4 duplicate `staff-*` objects from S3, added `zakon-osnovanje-finki.md`, tagged all 7 repo docs with `doc_type: administrative`, added `scripts/prepare_docs.py` (CLI prep), upgraded `upload.html` + `DocsFunction` for `.pdf`/`.pptx`/`.txt`/`.md` with Haiku metadata drafting and automatic KB sync, and added `GET /api/docs/download` for 5-minute presigned S3 links to uploaded originals.
- **Administrative vs. Study helper modes:** Added filterable `doc_type` metadata, mode toggle in `index.html`, mode forwarding in `ChatFunction`, and `HELPER_SYSTEM_PROMPT` + Bedrock KB metadata filtering in `rag/agent/agent.py`. Also added `ФИНКИ` → full faculty name search fallback and fixed `_script_reminder` so English/short inputs never drift into Croatian/Serbian.
- **Feedback & source annotation:** Added `POST /api/conversations/{id}/turns/{turn_id}/feedback`, DynamoDB `UpdateItem` permission, and persisted 👍/👎 + **Right sources? Yes / No** controls in `index.html`.
- **Simple evaluation:** Expanded `rag/eval/questions.json` to 25 questions and upgraded `scripts/eval_retrieval.py` with MRR, latency, citation hit rate, `--local-answers`, and `--save` reports.
  - **2026-12-18 retrieval baseline (25 questions):** `hit@1 = 17/22 (77.3%)`, `hit@5 = 20/22 (90.9%)`, `MRR = 0.841` (Cyrillic `0.773`, Latin `0.909`), `0` empty retrievals.
  - **2026-12-18 local agent sample (5 questions, Haiku 4.5):** `0/5` errors, `4/5` citation hits, `5.44 s` avg latency.

## 3. AWS Cost Impact

Net cost change is **essentially $0/month** (no fixed-cost or always-on resources added):
- `DocsFunction` 256 MB → 512 MB: negligible (only runs during staff uploads/downloads).
- S3 `originals/staff-*`: ~$0.023/GB-month (~$0.002/month for 100 MB of slides).
- Auto-draft metadata: ~$0.002 per uploaded document (1 small Haiku call).
- Feedback DynamoDB writes (`PAY_PER_REQUEST`): ~$0.00 at pilot scale.
- Bedrock KB sync: < $0.01 for 8 lecture decks (Titan V2 embeddings).

## 4. Open / Next Steps

1. Deploy `RagKbStack-dev` and `RagAppStack-dev` + run `python scripts/kb_upload.py` (tell the team first).
2. Upload lecture slide PDFs via `/upload.html` in **Educational** mode and test Study helper + clickable source downloads on `https://dev.timski.gavro.cc`.
3. Confirm with Filip / AWS whether Luna (`openai.gpt-5.6-luna` / `gpt-6-luna`) can be enabled; stay on English + Claude Haiku 4.5 until then.
4. Run full 25-question `--answers --save` eval and fill in `manual_score` for the final report.
