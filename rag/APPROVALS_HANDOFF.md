# Handoff: finishing the RAG proof of concept once Bedrock access is approved

## Where things stand (3 December 2026)

`dev` is deployed in eu-north-1 (`RagKbStack-dev`, `RagAppStack-dev`) and the full request
path works: CloudFront → API Gateway → Chat Lambda → AgentCore Runtime → agent container.
The agent runs in **stub mode**, so it echoes questions instead of answering them.
A new chat session takes about 2–3 s, and later messages about 0.3 s.

The four documents in `rag/documents/` are uploaded to the `dev` documents bucket, but
the Knowledge Base has **not been synced**, so it is empty.

What blocks the rest is the account's Bedrock access in eu-north-1:

| Needed for | Model | Current error |
|---|---|---|
| Syncing the Knowledge Base, and searching it | `amazon.titan-embed-text-v2:0` | `ThrottlingException: Too many requests` on the first call |
| Answering | `eu.anthropic.claude-haiku-4-5-20251001-v1:0` | "Model use case details have not been submitted", and the quotas are 0 |
| (Optional, the model the architecture names) | `eu.anthropic.claude-haiku-5-5` | "not available for this account" |

Not needed for this phase: Nova Micro (it belongs to the later ingestion pipeline).

## 1. Check what has been approved

```bash
source .venv/bin/activate && aws login
R=eu-north-1
aws bedrock-runtime invoke-model --region $R --model-id amazon.titan-embed-text-v2:0 \
  --cli-binary-format raw-in-base64-out --body '{"inputText":"тест"}' /tmp/emb.json && echo "Titan OK"
aws bedrock-runtime converse --region $R --model-id eu.anthropic.claude-haiku-4-5-20251001-v1:0 \
  --messages '[{"role":"user","content":[{"text":"Reply with OK"}]}]' --inference-config maxTokens=5 \
  --query "output.message.content[0].text" --output text
```

Approvals can arrive separately. Titan alone is enough for step 2.

## 2. When Titan works: fill the Knowledge Base and test search

```bash
python scripts/kb_upload.py --env dev        # uploads, syncs, waits; prints document counts
python scripts/eval_retrieval.py --env dev   # where the expected document ranks, per question
```

The sync should index 4 documents with no failures. In the evaluation, look at:

- **hit@5, Cyrillic vs Latin.** If Latin-script questions do much worse, that is expected:
  the agent rewrites them into Cyrillic before searching, but this script searches with
  the raw question. Judge Latin-script quality from the agent's answers in step 3.
- **Scores of the three unanswerable questions** (q19–q21). If they score as high as the
  answerable ones, the agent cannot rely on scores to notice "no answer", only on reading.

If retrieval is poor on Cyrillic questions too, the main suspects are:

- the article titles in the rules document, which sit at the end of the previous article
  (for example "ПРОВЕРКА НА ЗНАЕЊЕТО" ends Член 10 but belongs to Член 11);
- the 9,700-character article in the same document;
- Titan V2's Macedonian quality itself. Hybrid search on S3 Vectors directly is the
  alternative the architecture names.

## 3. When Haiku works: turn on real answers

```bash
cdk deploy --all -c env=dev -c stub=false
python scripts/eval_retrieval.py --env dev --answers   # every answer next to the expected one
```

Then try the site (`dev` is at the `SiteUrl` output, `https://dev.timski.gavro.cc`; sign in
with an allowlisted Google account). All outputs:

```bash
aws cloudformation describe-stacks --region eu-north-1 --stack-name RagAppStack-dev \
  --query "Stacks[0].Outputs" --output table
```

Check the answers against `expected_answer` in `rag/eval/questions.json`:

- q01 and q05 must pass on the note that the 2013 rulebook may be out of date (the FAQ is
  not in the documents yet);
- q19–q21 must say the documents don't answer them, never invent a figure or date;
- Latin-script questions should get Latin-script answers;
- each answer should name the document and article.

Also time a few answers. API Gateway gives up after 30 s; anything over about 15 s for a
warm session is a warning sign.

If Haiku 5.5 is approved later, switch with `-c model=eu.anthropic.claude-haiku-5-5`.

## If something fails

| Symptom | Where to look |
|---|---|
| Chat shows an error with `AccessDeniedException` | The agent role lacks permission for that model or inference profile: `infra/rag_app_stack.py`, `AgentPolicy` |
| Chat shows `ThrottlingException` | The quota is still 0 or very low; check Service Quotas → Amazon Bedrock |
| "The assistant is not available right now" | Chat Lambda logs in CloudWatch (`/aws/lambda/RagAppStack-dev-ChatFunction…`) |
| Agent errors | CloudWatch log group `/aws/bedrock-agentcore/runtimes/socrag_agent_dev-…` |
| Sync finishes with failures | `kb_upload.py` prints the failure reasons; a metadata-size error means a field must be added to `NON_FILTERABLE_KEYS` in `infra/rag_kb_stack.py` (then recreate the index) |

## Open items, independent of the approvals

- Review `rag/eval/questions.json` (written by Claude; expected answers in English).
- Add the FINKI FAQ to `rag/documents/`: it holds the current rules for exam attempts and
  credits needed to enrol in the next year.
- Move the article titles in `pravilnik-studii-prv-vtor-ciklus-finki.md` under their `# Член` headings.
- Sign-in is Google through Cognito, limited to the addresses in the SSM parameter
  `/socrag/allowed-emails`; the API rejects requests without a valid token. The API is also
  throttled to 2 requests/s for everyone together.
