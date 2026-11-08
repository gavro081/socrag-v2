#!/usr/bin/env python3
import sys

import aws_cdk as cdk

from infra.hello_stack import HelloStack

# The only environments anyone can deploy to. Add a name here to create a new one.
#   dev                    -> shared environment, deployed from the main branch
#   filip/dimitar/andrej   -> personal environments, deployed from your own branch
ALLOWED_ENVS = ("dev", "filip", "dimitar", "andrej")

app = cdk.App()
env_name = app.node.try_get_context("env")

if env_name not in ALLOWED_ENVS:
    got = f"'{env_name}'" if env_name else "nothing"
    sys.exit(
        f"\nERROR: invalid environment: got {got}.\n"
        f"Pass one of: {', '.join(ALLOWED_ENVS)}\n"
        f"Example: cdk deploy -c env=filip\n"
    )

HelloStack(
    app,
    f"HelloStack-{env_name}",
    env_name=env_name,
    env=cdk.Environment(region="eu-north-1"),
    tags={"env": env_name, "project": "socrag-v2"},
)
app.synth()
