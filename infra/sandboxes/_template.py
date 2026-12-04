"""Template for a personal sandbox stack. Copy it to infra/sandboxes/<your name>.py, add your
resources, then:

    cdk deploy Sandbox-<name> -c sandbox=<name>
    cdk destroy Sandbox-<name> -c sandbox=<name>   # when you're done

Name resources after yourself where a name is needed, so they're easy to find in the console.
Use the shared environment through self.shared (Knowledge Base id and ARN, documents bucket,
agent runtime ARN, API and site URLs) instead of creating copies of it.
"""
from constructs import Construct

from infra.sandbox_stack import SandboxStack


class Sandbox(SandboxStack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        # Example: a Lambda that searches the shared Knowledge Base.
        #
        # from aws_cdk import aws_iam as iam, aws_lambda as lambda_
        # fn = lambda_.Function(
        #     self, "Search",
        #     function_name=f"socrag-sandbox-{self.owner}-search",
        #     runtime=lambda_.Runtime.PYTHON_3_13,
        #     handler="index.handler",
        #     code=lambda_.Code.from_inline("def handler(event, context):\n    return 'hello'\n"),
        #     environment={"KNOWLEDGE_BASE_ID": self.shared.knowledge_base_id},
        # )
        # fn.add_to_role_policy(iam.PolicyStatement(
        #     actions=["bedrock:Retrieve"], resources=[self.shared.knowledge_base_arn],
        # ))
