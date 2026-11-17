# socrag-v2

A Python Lambda with a public URL, defined with AWS CDK (Python) and deployed to **eu-north-1**.

## Environments

Each environment is a separate CloudFormation stack with its own Lambda and URL.

| Env       | Stack                 | Deployed from        |
|-----------|-----------------------|----------------------|
| `dev`     | `HelloStack-dev`      | `main` branch        |
| `filip`   | `HelloStack-filip`    | `filip` branch       |
| `dimitar` | `HelloStack-dimitar`  | `dimitar` branch     |
| `andrej`  | `HelloStack-andrej`   | `andrej` branch      |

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
cdk deploy -c env=<yourname>       # prints HelloStack-<yourname>.SiteUrl

git add -A && git commit -m "..."
git push -u origin <yourname>
```

Then open a pull request into `main`.

## Deploying `dev`

Only from an up-to-date `main`:

```bash
git checkout main && git pull
cdk deploy -c env=dev
```

## Other commands

```bash
cdk diff -c env=<yourname>         # preview changes before deploying
cdk destroy -c env=<yourname>      # delete your environment
```
