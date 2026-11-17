# AWS Emulator for SocRAG v2

Use the repository helper instead of repeating Docker and certificate setup:

```bash
./scripts/aws-emulator.sh start
eval "$(./scripts/aws-emulator.sh env)"
./scripts/aws-emulator.sh check
```

Commands:

- `start` builds the ARM or x86 image when needed and starts the emulator on `127.0.0.1:9297`.
- `stop` stops the emulator and deletes its temporary resources.
- `status` reports whether it is running.
- `env` prints the AWS environment variables; use `eval` or source equivalent in the current shell.
- `check` verifies the HTTPS health endpoint and confirms account `000000000000`.
- `build` explicitly rebuilds the image.

The emulator is for local AWS SDK integration tests. It does not replace the Lambda runtime, Bedrock model behavior, Cognito/IAM security validation, or a real AWS deployment. Do not run `cdk deploy` with the emulator environment variables active.
