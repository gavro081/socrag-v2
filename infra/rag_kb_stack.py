"""Knowledge Base for the RAG proof of concept.

    documents bucket (documents/*.md + *.md.metadata.json, uploaded by scripts/kb_upload.py)
        │  sync (StartIngestionJob): Bedrock chunks each file hierarchically
        ▼  and embeds the chunks with Titan Text Embeddings V2
    Bedrock Knowledge Base ──stores / searches──► S3 Vectors index (1024 dims, cosine)

Creating these resources does not call any model; only a sync does.
"""

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_bedrock as bedrock
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3vectors as s3vectors
from constructs import Construct

EMBEDDING_MODEL_ID = "amazon.titan-embed-text-v2:0"
EMBEDDING_DIMENSIONS = 1024
DOCUMENTS_PREFIX = "documents/"

# Metadata keys stored with each vector that are never used in search filters.
# S3 Vectors allows only 2 KB of filterable metadata per vector, so the chunk text
# Bedrock stores (AMAZON_BEDROCK_*) and our long text attributes must be listed here.
NON_FILTERABLE_KEYS = [
    "AMAZON_BEDROCK_TEXT",
    "AMAZON_BEDROCK_METADATA",
    "title",
    "source_url",
    "assistant_note",
]


class RagKbStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, *, env_name: str, upload_origin: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        documents = s3.Bucket(
            self, "Documents",
            event_bridge_enabled=True,
            cors=[s3.CorsRule(allowed_origins=[upload_origin, "http://localhost:8000"],
                              allowed_methods=[s3.HttpMethods.PUT],
                              allowed_headers=["Content-Type", "If-None-Match", "x-amz-checksum-sha256",
                                               "x-amz-sdk-checksum-algorithm"])],
            lifecycle_rules=[s3.LifecycleRule(prefix=prefix, expiration=Duration.days(1))
                             for prefix in ("staging/", "processing/")],
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )

        self.documents_bucket = documents
        vector_bucket = s3vectors.CfnVectorBucket(
            self, "Vectors",
            vector_bucket_name=f"socrag-{env_name}-vectors",
        )
        vector_bucket.apply_removal_policy(RemovalPolicy.DESTROY)

        index = s3vectors.CfnIndex(
            self, "VectorIndex",
            vector_bucket_arn=vector_bucket.attr_vector_bucket_arn,
            index_name="documents",
            data_type="float32",
            dimension=EMBEDDING_DIMENSIONS,
            distance_metric="cosine",
            metadata_configuration=s3vectors.CfnIndex.MetadataConfigurationProperty(
                non_filterable_metadata_keys=NON_FILTERABLE_KEYS,
            ),
        )
        index.apply_removal_policy(RemovalPolicy.DESTROY)

        embedding_model_arn = (
            f"arn:{self.partition}:bedrock:{self.region}::foundation-model/{EMBEDDING_MODEL_ID}"
        )

        kb_role = iam.Role(
            self, "KnowledgeBaseRole",
            assumed_by=iam.ServicePrincipal(
                "bedrock.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": self.account},
                    "ArnLike": {
                        "aws:SourceArn": f"arn:{self.partition}:bedrock:{self.region}:{self.account}:knowledge-base/*"
                    },
                },
            ),
        )
        kb_policy = iam.Policy(
            self, "KnowledgeBasePolicy",
            roles=[kb_role],
            statements=[
                iam.PolicyStatement(
                    actions=["bedrock:InvokeModel"],
                    resources=[embedding_model_arn],
                ),
                iam.PolicyStatement(
                    actions=["s3:ListBucket"],
                    resources=[documents.bucket_arn],
                ),
                iam.PolicyStatement(
                    actions=["s3:GetObject"],
                    resources=[documents.arn_for_objects(f"{DOCUMENTS_PREFIX}*")],
                ),
                iam.PolicyStatement(
                    actions=[
                        "s3vectors:GetIndex",
                        "s3vectors:PutVectors",
                        "s3vectors:GetVectors",
                        "s3vectors:DeleteVectors",
                        "s3vectors:QueryVectors",
                    ],
                    resources=[index.attr_index_arn],
                ),
            ],
        )

        knowledge_base = bedrock.CfnKnowledgeBase(
            self, "KnowledgeBase",
            name=f"socrag-{env_name}",
            description="FINKI administrative documents (RAG proof of concept)",
            role_arn=kb_role.role_arn,
            knowledge_base_configuration=bedrock.CfnKnowledgeBase.KnowledgeBaseConfigurationProperty(
                type="VECTOR",
                vector_knowledge_base_configuration=bedrock.CfnKnowledgeBase.VectorKnowledgeBaseConfigurationProperty(
                    embedding_model_arn=embedding_model_arn,
                    embedding_model_configuration=bedrock.CfnKnowledgeBase.EmbeddingModelConfigurationProperty(
                        bedrock_embedding_model_configuration=bedrock.CfnKnowledgeBase.BedrockEmbeddingModelConfigurationProperty(
                            dimensions=EMBEDDING_DIMENSIONS,
                            embedding_data_type="FLOAT32",
                        ),
                    ),
                ),
            ),
            storage_configuration=bedrock.CfnKnowledgeBase.StorageConfigurationProperty(
                type="S3_VECTORS",
                s3_vectors_configuration=bedrock.CfnKnowledgeBase.S3VectorsConfigurationProperty(
                    index_arn=index.attr_index_arn,
                ),
            ),
        )
        # Bedrock checks the role's permissions when it creates the Knowledge Base.
        knowledge_base.node.add_dependency(kb_policy)

        data_source = bedrock.CfnDataSource(
            self, "DocumentsSource",
            name="documents",
            knowledge_base_id=knowledge_base.attr_knowledge_base_id,
            data_deletion_policy="DELETE",
            data_source_configuration=bedrock.CfnDataSource.DataSourceConfigurationProperty(
                type="S3",
                s3_configuration=bedrock.CfnDataSource.S3DataSourceConfigurationProperty(
                    bucket_arn=documents.bucket_arn,
                    inclusion_prefixes=[DOCUMENTS_PREFIX],
                ),
            ),
            # Small chunks are matched against the question; the larger parent
            # chunk around each match is what the model reads, so an article is
            # rarely cut in half.
            vector_ingestion_configuration=bedrock.CfnDataSource.VectorIngestionConfigurationProperty(
                chunking_configuration=bedrock.CfnDataSource.ChunkingConfigurationProperty(
                    chunking_strategy="HIERARCHICAL",
                    hierarchical_chunking_configuration=bedrock.CfnDataSource.HierarchicalChunkingConfigurationProperty(
                        level_configurations=[
                            bedrock.CfnDataSource.HierarchicalChunkingLevelConfigurationProperty(max_tokens=1500),
                            bedrock.CfnDataSource.HierarchicalChunkingLevelConfigurationProperty(max_tokens=300),
                        ],
                        overlap_tokens=60,
                    ),
                ),
            ),
        )

        self.knowledge_base_id = knowledge_base.attr_knowledge_base_id
        self.knowledge_base_arn = knowledge_base.attr_knowledge_base_arn
        self.data_source_id = data_source.attr_data_source_id

        CfnOutput(self, "DocumentsBucketName", value=documents.bucket_name)
        CfnOutput(self, "KnowledgeBaseId", value=knowledge_base.attr_knowledge_base_id)
        CfnOutput(self, "DataSourceId", value=data_source.attr_data_source_id)
