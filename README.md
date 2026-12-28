# socrag-v2

A chat assistant that answers questions about FINKI's rules from the faculty's own
documents, defined with AWS CDK (Python) and deployed to **eu-north-1**.

## How we work

SocRAG is a small research project: it will be benchmarked, never run in production.

There is **one shared environment, `dev`**, at https://dev.timski.gavro.cc. It holds
everything: the Knowledge Base and documents, the agent, the API, the site, and sign-in
(Cognito with Google). Nobody deploys a copy of it. Copies would each need their own Cognito
pool, Google redirect URI and Cloudflare record, and separate Knowledge Bases would drift apart.

- `dev` is deployed only from an up-to-date `main`.
- Agent and prompt changes are tried **locally** first, against the shared Knowledge Base and
  Bedrock: `scripts/agent_local.py`.
- Frontend changes are tried **locally** too, signed in through the shared Cognito:
  `scripts/frontend_local.py`.
- Extra resources only one person needs (a Lambda to try out, say) go in that person's
  **sandbox stack**, next to `dev` rather than in a copy of it. See [Sandbox stacks](#sandbox-stacks).
- Chunking or embedding experiments rebuild the index, which would break `dev` for everyone:
  do them on a temporary second Knowledge Base in your sandbox, and delete it afterwards.

## One-time setup

Requires Python 3.13+, Node.js, and AWS CLI v2.32+.

```bash
npm install -g aws-cdk@latest

git clone https://github.com/gavro081/socrag-v2.git
cd socrag-v2
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

aws configure set region eu-north-1
# Choose one authentication method:
aws login                 # IAM Identity Center / temporary credentials
# or: aws configure       # IAM user access keys
```

## Daily workflow

```bash
source .venv/bin/activate          # every new terminal
aws login                          # when the temporary session expires (IAM Identity Center)
git checkout main && git pull
```

We push straight to `main`; open a pull request only when you want someone on the team to
review a change.

### Trying changes locally

The local scripts need the agent's packages once: `pip install -r rag/agent/requirements.txt`.

```bash
python scripts/agent_local.py "Колку пати можам да полагам испит?"   # one question
python scripts/agent_local.py --eval q12,q17 --repeat 3                # test questions, 3 runs each
python scripts/agent_local.py --model eu.anthropic.claude-sonnet-4-6   # chat with another model
python scripts/frontend_local.py                                       # site at http://localhost:8000
```

`agent_local.py` runs `rag/agent/agent.py` on your machine with your edits; `frontend_local.py`
serves `rag/frontend/` and forwards sign-in and `/api` to `dev`. Both use the real Bedrock
quota (10 Haiku requests a minute for the whole account), so `agent_local.py` waits 20 s
between questions.

### Deploying `dev`

Only from an up-to-date `main`, and tell the team: it changes the site for everyone.

```bash
git checkout main && git pull
cdk deploy --all                   # Docker must be running
cdk deploy RagAppStack-dev         # or just the agent, API and site
```

Chats that were open during a deploy keep the old agent for about 15 minutes; sign out and
in again to get the new one.

### Conversation history

Chat Lambda stores conversations and citations in DynamoDB. On a follow-up it sends
up to six recent completed question and answer pairs (12,000 characters total).
After expiry the agent uses these messages to recover context. An active agent
keeps its own history while the last turn matches. Only results retrieved for
the current question can appear as its citations.

For offline tests, install `requirements-test.txt` and run
`python -m unittest discover -s tests -v`. The tests use Strands with simulated
model and Knowledge Base responses. The simulated browser preview and
`agent_local.py` bypass Chat Lambda. In contrast, `scripts/frontend_local.py`
forwards requests to the version currently deployed on shared dev.

### Sandbox stacks

For resources only you need. Copy `infra/sandboxes/_template.py` to
`infra/sandboxes/<yourname>.py` (`filip`, `dimitar` or `andrej`), add your resources, and:

```bash
cdk deploy Sandbox-<yourname> -c sandbox=<yourname>
cdk destroy Sandbox-<yourname> -c sandbox=<yourname>   # when you're done
```

Your stack gets the shared values (Knowledge Base id and ARN, documents bucket, agent runtime
ARN, API and site URLs) as `self.shared`, read from the `dev` stacks' outputs. It never
redeploys or locks the shared stacks. If something there is worth keeping, move it into the
shared stacks on `main`.

## RAG proof of concept

| Stack | What it holds |
|---|---|
| `RagKbStack-dev` | Documents bucket, S3 Vectors index, Bedrock Knowledge Base (Titan V2 embeddings, hierarchical chunking) |
| `RagAppStack-dev` | AgentCore Runtime, Chat and Docs Lambdas, DynamoDB chat history, authenticated HTTP API, CloudFront and Cognito |
| `RagCertStack-dev` | HTTPS certificate for dev.timski.gavro.cc (us-east-1, because CloudFront needs it there) |
| `Sandbox-<name>` | A teammate's own extra resources (optional) |

| Path | What it is |
|---|---|
| `rag/documents/` | The documents; each starts with a metadata header comment |
| `rag/agent/` | Strands agent with one tool that searches the Knowledge Base |
| `rag/chat_lambda/` | Passes chat messages from the API to the agent |
| `rag/docs_lambda/` | Validates staff uploads and writes Markdown and citation metadata to S3 |
| `rag/frontend/` | Chat and staff document upload pages, with shared styles and session helpers |
| `rag/eval/questions.json` | Test questions with expected documents and answers |
| `scripts/kb_upload.py` | Uploads the documents with their metadata and syncs the Knowledge Base |
| `scripts/eval_retrieval.py` | Runs the test questions against the Knowledge Base (and the deployed agent with `--answers`) |
| `scripts/agent_local.py` | Runs the agent locally against the shared Knowledge Base |
| `scripts/frontend_local.py` | Serves the frontend locally against the shared sign-in and API |
| `infra/sandboxes/` | Sandbox stacks, one file per teammate |

Docker must be running: the agent image is built for linux/arm64 during deploy.

```bash
python scripts/kb_upload.py           # upload the documents + sync (changes dev for everyone)
python scripts/eval_retrieval.py      # does each test question find the right document?
```

### Staff document uploads

Members of the Cognito `staff` group can choose **Upload document** in chat.
Upload one Markdown (1 MiB), UTF-8 text, PDF or PPTX file (5 MiB each), or a ZIP
up to 16 MiB containing up to three of those documents. Extraction is text only.
Select Administrative for regulations or Educational for Study helper material.
One mode and one auto-draft setting apply to the entire ZIP. Individual files
retain their own titles and sources, including [Markdown headers](rag/documents/README.md).

- **Single document** — The page sends the file to `POST /api/docs/uploads`.
  Docs Lambda saves it and requests a Knowledge Base sync.
- **ZIP** — The page creates a batch via `POST /api/docs/batches` and sends
  the archive to a private S3 staging key using a signed PUT. Wait for the
  upload confirmation before closing the page. The workflow continues on AWS.
  Reloading the page in the same tab resumes tracking the latest active batch.
  Only the creating staff member can read `GET /api/docs/batches/{id}`.

Folders are flattened. Matching staff output names replace previous uploads.
For example, `notes.pdf` and `notes.md` both target `documents/staff-notes.md`,
so a ZIP containing both is rejected. Originals of PDFs and presentations
are available to signed-in readers through short-lived download links.

[Step Functions](infra/zip_workflow.py) processes one document at a time.
After all results arrive, saved files can sync even if another file was
rejected. A failed rollback or uncertain write blocks the batch sync.
Avoid overlapping CLI or individual uploads during a batch because Bedrock
indexes the shared data source. Check the execution named with the batch UUID
in eu-north-1 if processing stops. For recovery, inspect all objects in
the [lock backup](docs/worklog/2026-12-13-codex-chat-history-and-uploads.md#watch-out),
including the original PDF or presentation when present. Temporary S3 inputs
expire after one day and DynamoDB job records have a seven-day TTL.

Deploy both stacks together after approval. The local frontend proxy uses the
deployed API. The standalone dev server only simulates single-file uploads.
For offline checks use `python -m unittest discover -s tests` and
`node tests/chat_sidebar.cjs` with Playwright and Chrome installed.

### Sign-in (one-time setup, already done)

Only signed-in users can call the API. Sign-in is through Cognito with **Google** as the
only option, and only email addresses on an allowlist can get in. Two things are created
by hand, never in code, before the first deploy:

1. A Google OAuth client (Google Cloud Console → APIs & Services → Credentials → OAuth
   client ID → Web application). Add `https://socrag-dev.auth.eu-north-1.amazoncognito.com/oauth2/idpresponse`
   as an authorized redirect URI. Store its ID and secret:

   ```bash
   aws secretsmanager create-secret --region eu-north-1 --name socrag/google-oauth \
     --secret-string '{"client_id":"<id>","client_secret":"<secret>"}'
   ```

2. The allowlist: exact addresses and/or whole domains, comma-separated.

   ```bash
   aws ssm put-parameter --region eu-north-1 --name /socrag/allowed-emails --type StringList \
     --value "anna@gmail.com,@finki.ukim.mk" --overwrite
   ```

   Changes apply to the next sign-in. Someone already signed in stays until their user is
   deleted from the `socrag-dev` user pool.

### Custom domain

`dev` is served at `dev.timski.gavro.cc` (`DOMAIN_NAME` in `app.py`). The DNS is on
Cloudflare, so CDK can't create the records; add them by hand in Cloudflare, both as
**DNS only** (grey cloud):

- the certificate validation CNAME. `RagCertStack-dev` (us-east-1) waits during deploy
  until it exists; `aws acm describe-certificate --region us-east-1 --certificate-arn <arn>`
  shows the name and value;
- `dev.timski` CNAME → the `CloudFrontDomain` output of `RagAppStack-dev`.

Only Filip has access to Cloudflare and to the Google OAuth client.

### Model and stub mode

The agent answers with Claude Haiku 4.5 through the EU inference profile; change the
model with `-c model=<model or inference profile id>`. Deploy with `-c stub=true` to
put the agent in **stub mode**, where it echoes questions without calling a model, for
testing the request path without using model quota.

## Other commands

```bash
cdk diff --all                     # preview changes to dev before deploying
cdk diff Sandbox-<yourname> -c sandbox=<yourname>
```
