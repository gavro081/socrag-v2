"""TLS certificate for an environment's custom domain (CloudFront requires us-east-1).

The domain's DNS is on Cloudflare, which CDK can't edit. ACM validates the certificate
by looking for a CNAME record, so this stack's deploy waits (up to 72 hours) until that
record exists in Cloudflare. Find the record to add with:

    aws acm list-certificates --region us-east-1
    aws acm describe-certificate --region us-east-1 --certificate-arn <arn> \
        --query "Certificate.DomainValidationOptions[0].ResourceRecord"
"""

from aws_cdk import Stack
from aws_cdk import aws_certificatemanager as acm
from constructs import Construct


class CertStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, *, domain_name: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self.certificate = acm.Certificate(
            self, "Certificate",
            domain_name=domain_name,
            validation=acm.CertificateValidation.from_dns(),
        )
