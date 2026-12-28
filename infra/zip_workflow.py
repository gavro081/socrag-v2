"""Batch upload resources in the shared app stack."""
from aws_cdk import ArnFormat, Duration, RemovalPolicy, Stack
from aws_cdk import aws_apigatewayv2 as api_gw
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_dynamodb as db
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_stepfunctions as sfn
from aws_cdk import aws_stepfunctions_tasks as tasks


def _workflow(scope, extractor, worker, sync, recorder):
    def task(name, function, **kwargs):
        step = tasks.LambdaInvoke(scope, name, lambda_function=function,
                                  payload_response_only=True, retry_on_service_exceptions=False, **kwargs)
        step.add_retry(errors=["Lambda.ServiceException", "Lambda.AWSLambdaException",
                               "Lambda.SdkClientException", "Lambda.TooManyRequestsException",
                               "ClientError", "EndpointConnectionError", "ReadTimeoutError", "TimeoutError"],
                       interval=Duration.seconds(2), backoff_rate=2, max_attempts=3)
        return step

    failed = sfn.Fail(scope, "BatchFailed")

    def stop(name, status, error):
        return task(name, recorder, payload=sfn.TaskInput.from_object({
            "batch_id.$": "$.batch_id", "status": status, "error": error,
        })).next(failed)

    recovery = stop("RequireRecovery", "NEEDS_RECOVERY", "Check document storage before syncing.")
    extract = task("ExtractArchive", extractor)
    extract.add_catch(stop("ExtractionFailed", "FAILED", "Could not extract the ZIP."),
                      result_path=sfn.JsonPath.DISCARD)

    # Catch within the iteration so the Map can still collect the other outcomes.
    process = task("ProcessDocument", worker)
    process.add_catch(sfn.Pass(scope, "UncertainWrite", result=sfn.Result.from_string("needs_recovery")))
    files = sfn.Map(scope, "ProcessFiles", items_path="$.files", max_concurrency=1,
                    result_path="$.results", item_selector={
                        "batch_id.$": "$.batch_id", "doc_type.$": "$.doc_type",
                        "auto_metadata.$": "$.auto_metadata", "file.$": "$$.Map.Item.Value",
                    })
    files.item_processor(process)
    files.add_catch(recovery, result_path=sfn.JsonPath.DISCARD)
    summary = sfn.Pass(scope, "SummarizeResults", result_path="$.summary", parameters={
        "has_saved.$": "States.ArrayContains($.results, 'saved')",
        "has_rejected.$": "States.ArrayContains($.results, 'rejected')",
        "needs_recovery.$": "States.ArrayContains($.results, 'needs_recovery')",
    })

    # The same task starts the job or checks the ID saved on a previous invocation.
    ingestion = task("StartOrCheckSync", sync, result_path="$.sync")
    ingestion.add_catch(stop("SyncUnconfirmed", "SYNC_UNCONFIRMED", "Could not confirm indexing."),
                        result_path=sfn.JsonPath.DISCARD)
    wait = sfn.Wait(scope, "WaitForBedrock", time=sfn.WaitTime.duration(Duration.seconds(15)))
    done = sfn.Succeed(scope, "BatchComplete")
    check = sfn.Choice(scope, "SyncStatus")
    check.when(sfn.Condition.string_equals("$.sync", "WAIT"), wait.next(ingestion))
    check.when(sfn.Condition.or_(sfn.Condition.string_equals("$.sync", "COMPLETED"),
                                 sfn.Condition.string_equals("$.sync", "PARTIAL_SUCCESS")), done)
    check.otherwise(failed)
    ingestion.next(check)

    decide = sfn.Choice(scope, "SafeToSync")
    decide.when(sfn.Condition.boolean_equals("$.summary.needs_recovery", True), recovery)
    decide.when(sfn.Condition.boolean_equals("$.summary.has_saved", True), ingestion)
    decide.otherwise(stop("NothingSaved", "FAILED", "No documents could be saved."))
    files.next(summary).next(decide)
    valid = sfn.Choice(scope, "InvalidArchive")
    valid.when(sfn.Condition.boolean_equals("$.invalid", True), failed).otherwise(files)
    return sfn.StateMachine(scope, "ZipUploads", state_machine_type=sfn.StateMachineType.STANDARD,
                            definition_body=sfn.DefinitionBody.from_chainable(extract.next(valid)),
                            timeout=Duration.minutes(45))


def add_zip_uploads(scope, *, api, authorizer, docs, bucket, code, model_id, model_resources,
                    kb_id, kb_arn, data_source_id):
    jobs = db.Table(scope, "UploadJobs", partition_key=db.Attribute(name="batch_id", type=db.AttributeType.STRING),
                    billing_mode=db.BillingMode.PAY_PER_REQUEST, time_to_live_attribute="expires_at",
                    removal_policy=RemovalPolicy.DESTROY)
    docs.add_environment("UPLOAD_JOBS", jobs.table_name)
    jobs.grant(docs, "dynamodb:GetItem", "dynamodb:PutItem")
    docs.add_to_role_policy(iam.PolicyStatement(actions=["s3:PutObject"],
                                                resources=[bucket.arn_for_objects("staging/*/archive.zip")]))
    for name, method, path in [("CreateBatch", api_gw.HttpMethod.POST, "/api/docs/batches"),
                               ("BatchStatus", api_gw.HttpMethod.GET, "/api/docs/batches/{id}")]:
        api.add_routes(path=path, methods=[method], authorizer=authorizer,
                       integration=integrations.HttpLambdaIntegration(name, docs))

    def function(name, handler, **env):
        fn = lambda_.Function(scope, name, code=code, handler=handler, memory_size=512,
                              timeout=Duration.seconds(90), runtime=lambda_.Runtime.PYTHON_3_13,
                              architecture=lambda_.Architecture.ARM_64,
                              environment={"UPLOAD_JOBS": jobs.table_name, "DOCUMENTS_BUCKET": bucket.bucket_name,
                                           "REGION": Stack.of(scope).region, **env})
        jobs.grant(fn, "dynamodb:GetItem", "dynamodb:UpdateItem")
        return fn

    def grant_read(fn, pattern):
        fn.add_to_role_policy(iam.PolicyStatement(actions=["s3:GetObject"],
                                                  resources=[bucket.arn_for_objects(pattern)]))

    extractor = function("ExtractZipFunction", "zip_tasks.extract")
    grant_read(extractor, "staging/*/archive.zip")
    extractor.add_to_role_policy(iam.PolicyStatement(actions=["s3:PutObject"],
                                                     resources=[bucket.arn_for_objects("processing/*")]))
    worker = function("ProcessFileFunction", "zip_tasks.process", MODEL_ID=model_id)
    grant_read(worker, "processing/*")
    worker.add_to_role_policy(iam.PolicyStatement(actions=["bedrock:InvokeModel"], resources=model_resources))
    for fn in (worker, docs):
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
            resources=[bucket.arn_for_objects(prefix + "/staff-*")
                       for prefix in ("documents", "originals", "upload-locks")]))
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:ListBucket"], resources=[bucket.bucket_arn],
            conditions={"StringLike": {"s3:prefix": ["documents/staff-*", "originals/staff-*"]}}))

    sync = function("BatchSyncFunction", "zip_tasks.sync", KNOWLEDGE_BASE_ID=kb_id,
                    DATA_SOURCE_ID=data_source_id)
    sync.add_to_role_policy(iam.PolicyStatement(actions=["bedrock:StartIngestionJob", "bedrock:GetIngestionJob"],
                                               resources=[kb_arn]))
    recorder = function("BatchFailureFunction", "zip_tasks.finish")
    machine = _workflow(scope, extractor, worker, sync, recorder)
    execution_arn = Stack.of(scope).format_arn(
        service="states", resource="execution", resource_name=f"{machine.state_machine_name}:*",
        arn_format=ArnFormat.COLON_RESOURCE_NAME)
    docs.add_to_role_policy(iam.PolicyStatement(actions=["states:DescribeExecution"], resources=[execution_arn]))
    starter = function("StartZipFunction", "batches.start", WORKFLOW_ARN=machine.state_machine_arn)
    machine.grant_start_execution(starter)
    grant_read(starter, "staging/*/archive.zip")
    events.Rule(scope, "ZipCreated", event_pattern=events.EventPattern(
        source=["aws.s3"], detail_type=["Object Created"],
        detail={"bucket": {"name": [bucket.bucket_name]}, "object": {"key": [{"wildcard": "staging/*/archive.zip"}]}},
    ), targets=[targets.LambdaFunction(starter)])
