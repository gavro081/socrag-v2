#!/usr/bin/env python3
import aws_cdk as cdk

from infra.hello_stack import HelloStack

app = cdk.App()
HelloStack(app, "HelloStack", env=cdk.Environment(region="eu-north-1"))
app.synth()
