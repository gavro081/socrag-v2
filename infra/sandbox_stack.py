"""Base for personal sandbox stacks: extra resources one teammate wants to try out
(a Lambda, a queue, a second Knowledge Base for a chunking experiment), next to the shared
`dev` environment rather than in a copy of it.

Each teammate's sandbox lives in infra/sandboxes/<name>.py (start from _template.py) and is
deployed on its own:

    cdk deploy Sandbox-<name> -c sandbox=<name>
    cdk destroy Sandbox-<name> -c sandbox=<name>   # when you're done

The shared stacks' values arrive as plain strings (read from their outputs when the app is
synthesized), not as CDK cross-stack references. So a sandbox never redeploys or locks the
shared stacks, and deleting it can't break them. If something in a sandbox turns out to be
worth keeping, move it into the shared stacks on main.
"""
from dataclasses import dataclass

import boto3
from aws_cdk import Stack
from constructs import Construct


@dataclass(frozen=True)
class SharedOutputs:
    """Values of the shared `dev` stacks that a sandbox may use."""

    knowledge_base_id: str
    knowledge_base_arn: str
    documents_bucket_name: str
    agent_runtime_arn: str
    api_url: str
    site_url: str


def _outputs(cfn, stack: str) -> dict[str, str]:
    outputs = cfn.describe_stacks(StackName=stack)["Stacks"][0].get("Outputs", [])
    return {o["OutputKey"]: o["OutputValue"] for o in outputs}


def shared_outputs(region: str, env_name: str) -> SharedOutputs:
    cfn = boto3.client("cloudformation", region_name=region)
    kb = _outputs(cfn, f"RagKbStack-{env_name}")
    app = _outputs(cfn, f"RagAppStack-{env_name}")
    account = boto3.client("sts", region_name=region).get_caller_identity()["Account"]
    return SharedOutputs(
        knowledge_base_id=kb["KnowledgeBaseId"],
        knowledge_base_arn=f"arn:aws:bedrock:{region}:{account}:knowledge-base/{kb['KnowledgeBaseId']}",
        documents_bucket_name=kb["DocumentsBucketName"],
        agent_runtime_arn=app["AgentRuntimeArn"],
        api_url=app["ApiUrl"],
        site_url=app["SiteUrl"],
    )


class SandboxStack(Stack):
    """Subclass this in infra/sandboxes/<name>.py as `Sandbox`, and add resources in __init__."""

    def __init__(self, scope: Construct, construct_id: str, *, owner: str,
                 shared: SharedOutputs, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self.owner = owner
        self.shared = shared
