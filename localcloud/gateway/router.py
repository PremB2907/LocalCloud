from __future__ import annotations

import re
from urllib.parse import parse_qs

from localcloud.core.context import RequestContext


SIGV4_CRED_RE = re.compile(r"Credential=([^/\s]+)/(\d{8})/([^/\s]+)/([^/\s]+)/aws4_request")


def identify_request(ctx: RequestContext, allow_account_override: bool = True) -> RequestContext:
    """Identify target AWS service, region, account, and protocol from request metadata."""
    auth = ctx.header("Authorization")
    if auth:
        match = SIGV4_CRED_RE.search(auth)
        if match:
            access_key, _date, region, service = match.groups()
            if region:
                ctx.region = region
            if service:
                ctx.service = service
            ctx.extra["access_key_id"] = access_key
            if allow_account_override and access_key and access_key.isdigit() and len(access_key) == 12:
                ctx.account_id = access_key

    # Account override header only permitted in permissive simulation mode
    if allow_account_override:
        acct_hdr = ctx.header("X-LocalCloud-Account-Id")
        if acct_hdr:
            ctx.account_id = acct_hdr

    target = ctx.header("X-Amz-Target")
    if target and "." in target:
        prefix, op = target.split(".", 1)
        ctx.operation = op
        if prefix.startswith("DynamoDB_"):
            ctx.service = "dynamodb"
            ctx.protocol = "aws-json-1.0"
        elif prefix.startswith("AmazonSQS"):
            ctx.service = "sqs"
            ctx.protocol = "aws-json-1.0"
        elif prefix.startswith("Logs_"):
            ctx.service = "logs"
            ctx.protocol = "aws-json-1.1"
        elif prefix.startswith("AmazonSSM"):
            ctx.service = "ssm"
            ctx.protocol = "aws-json-1.1"
        elif prefix.startswith("TrentService"):
            ctx.service = "kms"
            ctx.protocol = "aws-json-1.1"
        elif prefix.startswith("secretsmanager"):
            ctx.service = "secretsmanager"
            ctx.protocol = "aws-json-1.1"
        elif prefix.startswith("AWSEvents"):
            ctx.service = "events"
            ctx.protocol = "aws-json-1.1"
        return ctx

    # AWS Query / EC2 Query via form body or query params
    content_type = ctx.header("Content-Type").lower()
    if "application/x-www-form-urlencoded" in content_type and ctx.body:
        form = parse_qs(ctx.body.decode("utf-8", errors="replace"), keep_blank_values=True)
        action = (form.get("Action") or [""])[0]
        if action:
            ctx.operation = action
            ctx.extra["form"] = form
            if not ctx.service:
                if action in {"GetCallerIdentity", "AssumeRole", "GetSessionToken"}:
                    ctx.service = "sts"
                elif "Queue" in action or "Message" in action:
                    ctx.service = "sqs"
                elif "Topic" in action or "Subscription" in action or action in {"Publish", "Subscribe", "Unsubscribe"}:
                    ctx.service = "sns"
            ctx.protocol = "aws-query"
            return ctx

    if "Action" in ctx.query_params:
        ctx.operation = ctx.query_params["Action"][0]
        ctx.extra["form"] = ctx.query_params
        ctx.protocol = "aws-query"
        return ctx

    # REST-JSON path routing for Lambda and API Gateway
    if ctx.path.startswith("/2015-03-31/functions"):
        ctx.service = "lambda"
        ctx.protocol = "rest-json"
        return ctx
    if ctx.path.startswith("/restapis"):
        ctx.service = "apigateway"
        ctx.protocol = "rest-json"
        return ctx
    if ctx.path.startswith("/v2/apis") or ctx.path.startswith("/execute-api/"):
        ctx.service = "apigatewayv2"
        ctx.protocol = "rest-json"
        return ctx

    # Default S3 REST-XML
    if ctx.service == "s3" or not ctx.service:
        ctx.service = "s3"
        ctx.protocol = "rest-xml"

    return ctx

