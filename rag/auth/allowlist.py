"""Cognito pre sign-up trigger: only email addresses on the allowlist may create an account.

Signing in with Google creates the Cognito user the first time, which runs this trigger.
The allowlist is the SSM parameter named by ALLOWLIST_PARAMETER: a StringList of exact
addresses (anna@gmail.com) and/or whole domains (@finki.ukim.mk). Changes apply to new
sign-ins at once; a user who already signed in stays until deleted from the user pool.
"""

import logging
import os

import boto3

ALLOWLIST_PARAMETER = os.environ["ALLOWLIST_PARAMETER"]

log = logging.getLogger()
log.setLevel(logging.INFO)
ssm = boto3.client("ssm")


def _allowed() -> set[str]:
    value = ssm.get_parameter(Name=ALLOWLIST_PARAMETER)["Parameter"]["Value"]
    return {entry.strip().lower() for entry in value.split(",") if entry.strip()}


def handler(event, context):
    email = (event["request"].get("userAttributes", {}).get("email") or "").strip().lower()
    allowed = _allowed()
    domain = "@" + email.rsplit("@", 1)[-1] if "@" in email else None
    if email and (email in allowed or domain in allowed):
        log.info("sign-up allowed: %s", email)
        return event
    log.warning("sign-up refused: %s", email or "<no email>")
    raise Exception("This account is not allowed to use SocRAG yet.")
