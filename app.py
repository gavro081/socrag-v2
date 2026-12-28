#!/usr/bin/env python3
"""CDK entry point.

There is one shared environment, `dev`, deployed only from `main`. It holds everything:
Knowledge Base, agent runtime, API, site, Cognito with Google. Nobody deploys a copy of it;
agent and frontend changes are tried locally against it (scripts/agent_local.py,
scripts/frontend_local.py).

A teammate who needs extra resources of their own (a Lambda to try out, say) puts them in
a sandbox stack: infra/sandboxes/<name>.py, deployed with
    cdk deploy Sandbox-<name> -c sandbox=<name>

Options for the shared stacks:
    -c model=<Bedrock model or inference profile id>   (default: Haiku 4.5 via the EU profile)
    -c stub=true    echo questions without calling Bedrock (default: call the model),
                    for testing the request path without using model quota
"""
import importlib
import re
import sys

import aws_cdk as cdk

from infra.cert_stack import CertStack
from infra.rag_app_stack import RagAppStack
from infra.rag_kb_stack import RagKbStack
from infra.sandbox_stack import shared_outputs

ENV_NAME = "dev"
DOMAIN_NAME = "dev.timski.gavro.cc"  # DNS on Cloudflare, records added by hand
REGION = "eu-north-1"
TEAM = ("filip", "dimitar", "andrej")  # who may have a sandbox stack

app = cdk.App()

if app.node.try_get_context("env") not in (None, ENV_NAME):
    sys.exit(
        "\nERROR: there are no personal environments any more; everything shared is in 'dev'.\n"
        "Deploy dev (from main):   cdk deploy --all\n"
        "Your own extra resources: cdk deploy Sandbox-<name> -c sandbox=<name>\n"
    )

region = cdk.Environment(region=REGION)
tags = {"env": ENV_NAME, "project": "socrag-v2"}

cert_stack = CertStack(
    app, f"RagCertStack-{ENV_NAME}",
    domain_name=DOMAIN_NAME,
    env=cdk.Environment(region="us-east-1"),  # CloudFront only uses certificates from us-east-1
    cross_region_references=True,
    tags=tags,
)

kb = RagKbStack(app, f"RagKbStack-{ENV_NAME}", env_name=ENV_NAME, env=region, tags=tags,
                upload_origin=f"https://{DOMAIN_NAME}")
RagAppStack(
    app,
    f"RagAppStack-{ENV_NAME}",
    env_name=ENV_NAME,
    knowledge_base_id=kb.knowledge_base_id,
    data_source_id=kb.data_source_id,
    documents_bucket=kb.documents_bucket,
    knowledge_base_arn=kb.knowledge_base_arn,
    model_id=app.node.try_get_context("model") or "eu.anthropic.claude-haiku-4-5-20251001-v1:0",
    stub_mode=str(app.node.try_get_context("stub") or "false").lower() == "true",
    domain_name=DOMAIN_NAME,
    certificate=cert_stack.certificate,
    env=region,
    cross_region_references=True,
    tags=tags,
)

sandbox = app.node.try_get_context("sandbox")
if sandbox:
    if sandbox not in TEAM or not re.fullmatch(r"[a-z]+", sandbox):
        sys.exit(f"\nERROR: unknown sandbox '{sandbox}'. Pass one of: {', '.join(TEAM)}\n")
    try:
        module = importlib.import_module(f"infra.sandboxes.{sandbox}")
    except ModuleNotFoundError:
        sys.exit(
            f"\nERROR: infra/sandboxes/{sandbox}.py doesn't exist yet.\n"
            f"Copy infra/sandboxes/_template.py to infra/sandboxes/{sandbox}.py and add your resources.\n"
        )
    module.Sandbox(
        app, f"Sandbox-{sandbox}",
        owner=sandbox,
        shared=shared_outputs(REGION, ENV_NAME),
        env=region,
        tags={"project": "socrag-v2", "sandbox": sandbox},
    )

app.synth()
