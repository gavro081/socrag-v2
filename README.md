# socrag-v2

A chat assistant that answers questions about FINKI's rules from the faculty's own
documents, defined with AWS CDK (Python) and deployed to **eu-north-1**.

## Environments

Each environment is its own set of stacks (`RagKbStack-<env>` and `RagAppStack-<env>`)
with its own Knowledge Base, agent and URL.

| Env       | Deployed from        |
|-----------|----------------------|
| `dev`     | `main` branch        |
| `filip`   | `filip` branch       |
| `dimitar` | `dimitar` branch     |
| `andrej`  | `andrej` branch      |

Any other value is rejected, so a typo can't create a stray stack. To add an
environment, add it to `ALLOWED_ENVS` in `app.py`.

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
# If using IAM Identity Center:
aws login                          # when the temporary session expires
# If using configured IAM user keys, no aws login is needed

# Work on your own branch, deploy to your own env
git checkout -b <yourname>         # first time; afterwards: git checkout <yourname>
cdk deploy --all -c env=<yourname> # prints each stack's URLs

git add -A && git commit -m "..."
git push -u origin <yourname>
```

Then open a pull request into `main`.

## Deploying `dev`

Only from an up-to-date `main`:

```bash
git checkout main && git pull
cdk deploy --all -c env=dev
```

`--all` deploys both stacks of the environment. To deploy just one, name it instead:
`cdk deploy RagAppStack-<yourname> -c env=<yourname>`.

## RAG proof of concept

| Stack | What it holds |
|---|---|
| `RagKbStack-<env>` | Documents bucket, S3 Vectors index, Bedrock Knowledge Base (Titan V2 embeddings, hierarchical chunking) |
| `RagAppStack-<env>` | Agent on AgentCore Runtime, Chat Lambda, HTTP API (`POST /api/chat`, throttled), frontend on CloudFront |

| Path | What it is |
|---|---|
| `rag/documents/` | The documents; each starts with a metadata header comment |
| `rag/agent/` | Strands agent with one tool that searches the Knowledge Base |
| `rag/chat_lambda/` | Passes chat messages from the API to the agent |
| `rag/frontend/` | Single-page chat UI |
| `rag/eval/questions.json` | Test questions with expected documents and answers |
| `scripts/kb_upload.py` | Uploads the documents with their metadata and syncs the Knowledge Base |
| `scripts/eval_retrieval.py` | Runs the test questions against the Knowledge Base (and the agent with `--answers`) |

Docker must be running: the agent image is built for linux/arm64 during deploy.

```bash
cdk deploy --all -c env=<yourname>
python scripts/kb_upload.py --env <yourname>          # upload + sync (needs Titan access)
python scripts/eval_retrieval.py --env <yourname>     # retrieval check (needs Titan access)
```

### Sign-in (one-time setup per AWS account)

Only signed-in users can call the API. Sign-in is through Cognito with **Google** as the
only option, and only email addresses on an allowlist can get in. Two things are created
by hand, never in code, before the first deploy:

1. A Google OAuth client (Google Cloud Console → APIs & Services → Credentials → OAuth
   client ID → Web application). Add `https://socrag-<env>.auth.eu-north-1.amazoncognito.com/oauth2/idpresponse`
   as an authorized redirect URI for every environment. Store its ID and secret:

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
   deleted from the `socrag-<env>` user pool.

### Custom domain

`dev` is served at `dev.timski.gavro.cc` (set in `DOMAINS` in `app.py`). The DNS is on
Cloudflare, so CDK can't create the records; add them by hand in Cloudflare, both as
**DNS only** (grey cloud):

- the certificate validation CNAME. `RagCertStack-<env>` (us-east-1) waits during deploy
  until it exists; `aws acm describe-certificate --region us-east-1 --certificate-arn <arn>`
  shows the name and value;
- `dev.timski` CNAME → the `CloudFrontDomain` output of `RagAppStack-<env>`.

### Stub mode

The agent starts in **stub mode**: it echoes questions without calling a model, so
the whole request path can be deployed and tested before the account has Bedrock
model access. To call the model, redeploy with `-c stub=false`. The model defaults to
Claude Haiku 4.5 through the EU inference profile; change it with
`-c model=<model or inference profile id>`.

## Other commands

```bash
cdk diff --all -c env=<yourname>   # preview changes before deploying
cdk destroy --all -c env=<yourname> # delete your environment
```
