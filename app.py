#!/usr/bin/env python3
import sys

import aws_cdk as cdk

from infra.cert_stack import CertStack
from infra.rag_app_stack import RagAppStack
from infra.rag_kb_stack import RagKbStack

# The only environments anyone can deploy to. Add a name here to create a new one.
#   dev                    -> shared environment, deployed from the main branch
#   filip/dimitar/andrej   -> personal environments, deployed from your own branch
ALLOWED_ENVS = ("dev", "filip", "dimitar", "andrej")

# Custom domains (DNS on Cloudflare). Environments not listed use the CloudFront URL.
DOMAINS = {"dev": "dev.timski.gavro.cc"}

app = cdk.App()
env_name = app.node.try_get_context("env")

if env_name not in ALLOWED_ENVS:
    got = f"'{env_name}'" if env_name else "nothing"
    sys.exit(
        f"\nERROR: invalid environment: got {got}.\n"
        f"Pass one of: {', '.join(ALLOWED_ENVS)}\n"
        f"Example: cdk deploy --all -c env=filip\n"
    )

region = cdk.Environment(region="eu-north-1")
tags = {"env": env_name, "project": "socrag-v2"}

# RAG proof of concept. Options:
#   -c model=<Bedrock model or inference profile id>   (default: Haiku 4.5 via the EU profile)
#   -c stub=true    echo questions without calling Bedrock (default: call the model),
#                   for testing the request path without using model quota
domain_name = DOMAINS.get(env_name)
certificate = None
if domain_name:
    cert_stack = CertStack(
        app, f"RagCertStack-{env_name}",
        domain_name=domain_name,
        env=cdk.Environment(region="us-east-1"),  # CloudFront only uses certificates from us-east-1
        cross_region_references=True,
        tags=tags,
    )
    certificate = cert_stack.certificate

kb = RagKbStack(app, f"RagKbStack-{env_name}", env_name=env_name, env=region, tags=tags)
RagAppStack(
    app,
    f"RagAppStack-{env_name}",
    env_name=env_name,
    knowledge_base_id=kb.knowledge_base_id,
    knowledge_base_arn=kb.knowledge_base_arn,
    model_id=app.node.try_get_context("model") or "eu.anthropic.claude-haiku-4-5-20251001-v1:0",
    stub_mode=str(app.node.try_get_context("stub") or "false").lower() == "true",
    domain_name=domain_name,
    certificate=certificate,
    env=region,
    cross_region_references=bool(domain_name),
    tags=tags,
)
app.synth()
