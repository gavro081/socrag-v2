"""Request path for the RAG proof of concept.

    Browser ──sign in──► Cognito managed login ──► Google (allowlisted emails only)
       │
       └──► CloudFront ──/*──────► S3 (rag/frontend)
                │
                └──/api/*──► API Gateway HTTP API (Cognito JWT required, throttled) ──► Chat Lambda
                                                                                           │ InvokeAgentRuntime
                                                                                           ▼
                                           AgentCore Runtime (rag/agent container) ──► Bedrock model
                                                                                  └──► Knowledge Base Retrieve
"""

import shutil
import subprocess
import sys
from pathlib import Path

import jsii
from aws_cdk import BundlingOptions, CfnOutput, Duration, Fn, ILocalBundling, RemovalPolicy, SecretValue, Stack
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_apigatewayv2_authorizers as authorizers
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_bedrockagentcore as agentcore
from aws_cdk import aws_certificatemanager as acm
from aws_cdk import aws_cloudfront as cf
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ecr_assets as ecr_assets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_deployment as deployment
from constructs import Construct

RAG = Path(__file__).resolve().parents[1] / "rag"
LAMBDA_BOTO3 = "boto3==1.44.3"  # bundled: the runtime's boto3 may lack bedrock-agentcore
DOCS_PYPDF = "pypdf==7.4.1"  # pure Python: safe for local bundling onto linux/arm64 Lambda

# Created by hand once per account (see README), never in code:
#   Secrets Manager secret: JSON {"client_id": "...", "client_secret": "..."} of the Google OAuth client
#   SSM StringList parameter: allowed emails and/or @domains
GOOGLE_SECRET_NAME = "socrag/google-oauth"
ALLOWLIST_PARAMETER = "/socrag/allowed-emails"
LOCAL_FRONTEND_URL = "http://localhost:8000/"  # scripts/frontend_local.py


@jsii.implements(ILocalBundling)
class ChatLambdaBundle:
    """Builds the Chat Lambda zip on this machine: handler + a pinned boto3 (pure Python)."""

    def try_bundle(self, output_dir: str, *args, **kwargs) -> bool:
        shutil.copy(RAG / "chat_lambda" / "handler.py", Path(output_dir) / "handler.py")
        subprocess.run(
            [sys.executable, "-m", "pip", "install", LAMBDA_BOTO3, "--target", output_dir, "--quiet"],
            check=True,
        )
        return True


@jsii.implements(ILocalBundling)
class DocsLambdaBundle:
    """Builds the Docs Lambda zip on this machine: handler + metadata parser + pure-Python pypdf."""

    def try_bundle(self, output_dir: str, *args, **kwargs) -> bool:
        for name in ("handler.py", "document_processor.py", "markdown_metadata.py"):
            shutil.copy(RAG / "docs_lambda" / name, Path(output_dir) / name)
        subprocess.run(
            [sys.executable, "-m", "pip", "install", DOCS_PYPDF, "--target", output_dir, "--quiet"],
            check=True,
        )
        return True


class RagAppStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        env_name: str,
        knowledge_base_id: str,
        knowledge_base_arn: str,
        documents_bucket: s3.IBucket,
        model_id: str,
        stub_mode: bool,
        data_source_id: str | None = None,
        domain_name: str | None = None,
        certificate: acm.ICertificate | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # ---- Agent on AgentCore Runtime ------------------------------------------
        image = ecr_assets.DockerImageAsset(
            self, "AgentImage",
            directory=str(RAG / "agent"),
            platform=ecr_assets.Platform.LINUX_ARM64,
        )

        agent_role = iam.Role(
            self, "AgentRole",
            assumed_by=iam.ServicePrincipal(
                "bedrock-agentcore.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": self.account},
                    "ArnLike": {"aws:SourceArn": f"arn:{self.partition}:bedrock-agentcore:{self.region}:{self.account}:*"},
                },
            ),
        )
        image.repository.grant_pull(agent_role)

        # "eu.anthropic.claude-..." is a cross-Region inference profile; calls through it
        # also need permission on the underlying model in each EU Region it routes to.
        base_model_id = model_id.split(".", 1)[1] if model_id.startswith(("eu.", "global.")) else model_id
        agent_policy = iam.Policy(
            self, "AgentPolicy",
            roles=[agent_role],
            statements=[
                iam.PolicyStatement(
                    actions=["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
                    resources=[
                        f"arn:{self.partition}:bedrock:{self.region}:{self.account}:inference-profile/{model_id}",
                        f"arn:{self.partition}:bedrock:*::foundation-model/{base_model_id}",
                    ],
                ),
                iam.PolicyStatement(actions=["bedrock:Retrieve"], resources=[knowledge_base_arn]),
                iam.PolicyStatement(
                    actions=[
                        "logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents",
                        "logs:DescribeLogStreams", "logs:DescribeLogGroups",
                    ],
                    resources=[
                        f"arn:{self.partition}:logs:{self.region}:{self.account}:log-group:/aws/bedrock-agentcore/runtimes/*",
                        f"arn:{self.partition}:logs:{self.region}:{self.account}:log-group:*",
                    ],
                ),
                iam.PolicyStatement(
                    actions=[
                        "xray:PutTraceSegments", "xray:PutTelemetryRecords",
                        "xray:GetSamplingRules", "xray:GetSamplingTargets",
                    ],
                    resources=["*"],
                ),
                iam.PolicyStatement(
                    actions=["cloudwatch:PutMetricData"],
                    resources=["*"],
                    conditions={"StringEquals": {"cloudwatch:namespace": "bedrock-agentcore"}},
                ),
                iam.PolicyStatement(
                    actions=[
                        "bedrock-agentcore:GetWorkloadAccessToken",
                        "bedrock-agentcore:GetWorkloadAccessTokenForJWT",
                        "bedrock-agentcore:GetWorkloadAccessTokenForUserId",
                    ],
                    resources=[
                        f"arn:{self.partition}:bedrock-agentcore:{self.region}:{self.account}:workload-identity-directory/default",
                        f"arn:{self.partition}:bedrock-agentcore:{self.region}:{self.account}:workload-identity-directory/default/workload-identity/*",
                    ],
                ),
            ],
        )

        runtime = agentcore.CfnRuntime(
            self, "AgentRuntime",
            agent_runtime_name=f"socrag_agent_{env_name}",
            description="SocRAG proof-of-concept agent",
            role_arn=agent_role.role_arn,
            agent_runtime_artifact=agentcore.CfnRuntime.AgentRuntimeArtifactProperty(
                container_configuration=agentcore.CfnRuntime.ContainerConfigurationProperty(
                    container_uri=image.image_uri,
                ),
            ),
            network_configuration=agentcore.CfnRuntime.NetworkConfigurationProperty(network_mode="PUBLIC"),
            protocol_configuration="HTTP",
            environment_variables={
                "KNOWLEDGE_BASE_ID": knowledge_base_id,
                "MODEL_ID": model_id,
                "STUB_MODE": "true" if stub_mode else "false",
                "REGION": self.region,
            },
        )
        # AgentCore checks that the role can pull the image when it creates the runtime.
        runtime.node.add_dependency(agent_role)
        runtime.node.add_dependency(agent_policy)

        # ---- Chat Lambda + HTTP API ----------------------------------------------
        conversations = dynamodb.Table(
            self, "Conversations",
            partition_key=dynamodb.Attribute(name="user_id", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="conversation_id", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
        )
        messages = dynamodb.Table(
            self, "Messages",
            partition_key=dynamodb.Attribute(name="conversation_id", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="message_key", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
        )
        chat = lambda_.Function(
            self, "ChatFunction",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.handler",
            timeout=Duration.seconds(29),  # API Gateway gives up at 30 s
            memory_size=256,
            environment={
                "AGENT_RUNTIME_ARN": runtime.attr_agent_runtime_arn,
                "CONVERSATIONS_TABLE": conversations.table_name,
                "MESSAGES_TABLE": messages.table_name,
            },
            code=lambda_.Code.from_asset(
                str(RAG / "chat_lambda"),
                bundling=BundlingOptions(
                    image=lambda_.Runtime.PYTHON_3_13.bundling_image,
                    local=ChatLambdaBundle(),
                    command=[
                        "bash", "-c",
                        f"pip install {LAMBDA_BOTO3} -t /asset-output && cp handler.py /asset-output/",
                    ],
                ),
            ),
        )
        chat.add_to_role_policy(iam.PolicyStatement(
            actions=["bedrock-agentcore:InvokeAgentRuntime"],
            resources=[runtime.attr_agent_runtime_arn, f"{runtime.attr_agent_runtime_arn}/*"],
        ))
        conversations.grant(chat, "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query",
                            "dynamodb:DeleteItem", "dynamodb:ConditionCheckItem")
        messages.grant(chat, "dynamodb:Query", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem")

        api = apigw.HttpApi(self, "Api", create_default_stage=False)
        api.add_stage(
            "DefaultStage",
            stage_name="$default",
            auto_deploy=True,
            # No sign-in yet, so keep anyone with the URL from running up a Bedrock bill.
            throttle=apigw.ThrottleSettings(rate_limit=2, burst_limit=5),
        )

        # ---- Frontend on CloudFront ----------------------------------------------
        site = s3.Bucket(
            self, "Frontend",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )
        distribution = cf.Distribution(
            self, "Distribution",
            default_root_object="index.html",
            domain_names=[domain_name] if domain_name else None,
            certificate=certificate,
            default_behavior=cf.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(site),
                viewer_protocol_policy=cf.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
            ),
            additional_behaviors={
                "/api/*": cf.BehaviorOptions(
                    origin=origins.HttpOrigin(
                        Fn.select(2, Fn.split("/", api.api_endpoint)),
                        protocol_policy=cf.OriginProtocolPolicy.HTTPS_ONLY,
                        read_timeout=Duration.seconds(30),
                    ),
                    allowed_methods=cf.AllowedMethods.ALLOW_ALL,
                    cache_policy=cf.CachePolicy.CACHING_DISABLED,
                    origin_request_policy=cf.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
                    viewer_protocol_policy=cf.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                ),
            },
        )
        site_urls = [f"https://{distribution.distribution_domain_name}/"]
        if domain_name:
            site_urls.insert(0, f"https://{domain_name}/")

        # ---- Sign-in: Cognito user pool, Google as the only way in ---------------
        user_pool = cognito.UserPool(
            self, "UserPool",
            user_pool_name=f"socrag-{env_name}",
            self_sign_up_enabled=False,  # no username/password sign-ups; Google only
            sign_in_aliases=cognito.SignInAliases(email=True),
            removal_policy=RemovalPolicy.DESTROY,
        )

        allowlist = lambda_.Function(
            self, "AllowlistFunction",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="allowlist.handler",
            timeout=Duration.seconds(5),
            code=lambda_.Code.from_asset(str(RAG / "auth")),
            environment={"ALLOWLIST_PARAMETER": ALLOWLIST_PARAMETER},
        )
        allowlist.add_to_role_policy(iam.PolicyStatement(
            actions=["ssm:GetParameter"],
            resources=[f"arn:{self.partition}:ssm:{self.region}:{self.account}:parameter{ALLOWLIST_PARAMETER}"],
        ))
        user_pool.add_trigger(cognito.UserPoolOperation.PRE_SIGN_UP, allowlist)

        google = cognito.UserPoolIdentityProviderGoogle(
            self, "Google",
            user_pool=user_pool,
            client_id=SecretValue.secrets_manager(GOOGLE_SECRET_NAME, json_field="client_id").unsafe_unwrap(),
            client_secret_value=SecretValue.secrets_manager(GOOGLE_SECRET_NAME, json_field="client_secret"),
            scopes=["openid", "email", "profile"],
            attribute_mapping=cognito.AttributeMapping(
                email=cognito.ProviderAttribute.GOOGLE_EMAIL,
                email_verified=cognito.ProviderAttribute.other("email_verified"),
                fullname=cognito.ProviderAttribute.GOOGLE_NAME,
            ),
        )

        auth_domain = user_pool.add_domain(
            "AuthDomain",
            cognito_domain=cognito.CognitoDomainOptions(domain_prefix=f"socrag-{env_name}"),
        )

        client = user_pool.add_client(
            "WebClient",
            generate_secret=False,  # a browser app can't keep a secret; it uses PKCE instead
            supported_identity_providers=[cognito.UserPoolClientIdentityProvider.GOOGLE],
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=[cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL, cognito.OAuthScope.PROFILE],
                # The localhost URL lets scripts/frontend_local.py sign in against this pool.
                # Google only ever redirects to the Cognito domain, so the Google client
                # doesn't need it.
                callback_urls=site_urls + [LOCAL_FRONTEND_URL],
                logout_urls=site_urls + [LOCAL_FRONTEND_URL],
            ),
            access_token_validity=Duration.hours(1),
            id_token_validity=Duration.hours(1),
        )
        client.node.add_dependency(google)

        authorizer = authorizers.HttpUserPoolAuthorizer("CognitoAuthorizer", user_pool, user_pool_clients=[client])
        cognito.CfnUserPoolGroup(self, "StaffGroup", user_pool_id=user_pool.user_pool_id, group_name="staff")
        docs = lambda_.Function(
            self, "DocsFunction", runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64, handler="handler.handler",
            code=lambda_.Code.from_asset(
                str(RAG / "docs_lambda"),
                bundling=BundlingOptions(
                    image=lambda_.Runtime.PYTHON_3_13.bundling_image,
                    local=DocsLambdaBundle(),
                    command=[
                        "bash", "-c",
                        f"pip install {DOCS_PYPDF} -t /asset-output && cp handler.py document_processor.py markdown_metadata.py /asset-output/",
                    ],
                ),
            ),
            timeout=Duration.seconds(28), memory_size=512,
            environment={
                "DOCUMENTS_BUCKET": documents_bucket.bucket_name,
                "KNOWLEDGE_BASE_ID": knowledge_base_id,
                "DATA_SOURCE_ID": data_source_id or "",
                "MODEL_ID": model_id,
                "REGION": self.region,
            },
        )
        docs.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
            resources=[documents_bucket.arn_for_objects("documents/staff-*"),
                       documents_bucket.arn_for_objects("originals/staff-*"),
                       documents_bucket.arn_for_objects("upload-locks/staff-*")],
        ))
        docs.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:ListBucket"], resources=[documents_bucket.bucket_arn],
            conditions={"StringLike": {"s3:prefix": ["documents/staff-*", "originals/staff-*"]}},
        ))
        docs.add_to_role_policy(iam.PolicyStatement(
            actions=["bedrock:StartIngestionJob", "bedrock:GetIngestionJob"],
            resources=[knowledge_base_arn],
        ))
        docs.add_to_role_policy(iam.PolicyStatement(
            actions=["bedrock:InvokeModel"],
            resources=[
                f"arn:{self.partition}:bedrock:{self.region}:{self.account}:inference-profile/{model_id}",
                f"arn:{self.partition}:bedrock:*::foundation-model/{base_model_id}",
            ],
        ))
        api.add_routes(
            path="/api/docs/uploads", methods=[apigw.HttpMethod.POST],
            integration=integrations.HttpLambdaIntegration("Docs", docs), authorizer=authorizer,
        )
        api.add_routes(
            path="/api/docs/download", methods=[apigw.HttpMethod.GET],
            integration=integrations.HttpLambdaIntegration("DocsDownload", docs), authorizer=authorizer,
        )
        api.add_routes(
            path="/api/docs/sync-status", methods=[apigw.HttpMethod.GET],
            integration=integrations.HttpLambdaIntegration("DocsSyncStatus", docs), authorizer=authorizer,
        )
        chat_api = integrations.HttpLambdaIntegration("Chat", chat)
        api.add_routes(path="/api/chat", methods=[apigw.HttpMethod.POST],
                       integration=chat_api, authorizer=authorizer)
        api.add_routes(path="/api/conversations", methods=[apigw.HttpMethod.GET],
                       integration=chat_api, authorizer=authorizer)
        api.add_routes(path="/api/conversations/{id}", methods=[apigw.HttpMethod.GET, apigw.HttpMethod.DELETE],
                       integration=chat_api, authorizer=authorizer)
        api.add_routes(path="/api/conversations/{id}/turns/{turn_id}/feedback", methods=[apigw.HttpMethod.POST],
                       integration=chat_api, authorizer=authorizer)

        deployment.BucketDeployment(
            self, "DeployFrontend",
            sources=[
                deployment.Source.asset(str(RAG / "frontend")),
                deployment.Source.json_data("config.json", {
                    "authDomain": f"https://{auth_domain.domain_name}.auth.{self.region}.amazoncognito.com",
                    "clientId": client.user_pool_client_id,
                }),
            ],
            destination_bucket=site,
            distribution=distribution,
            distribution_paths=["/*"],
        )

        CfnOutput(self, "SiteUrl", value=site_urls[0].rstrip("/"))
        CfnOutput(self, "CloudFrontDomain", value=distribution.distribution_domain_name)
        CfnOutput(self, "GoogleRedirectUri",
                  value=f"https://{auth_domain.domain_name}.auth.{self.region}.amazoncognito.com/oauth2/idpresponse")
        CfnOutput(self, "ApiUrl", value=f"{api.api_endpoint}/api/chat")
        CfnOutput(self, "AgentRuntimeArn", value=runtime.attr_agent_runtime_arn)
