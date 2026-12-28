# api/lambda_handler.py
"""AWS Lambda entry point: the same FastAPI app, behind API Gateway (HTTP API).

Secrets (DATABASE_URL, READONLY_DB_PASSWORD) come from Secrets Manager, read once per cold
start, so they never sit in the function's plain environment variables or in Terraform state.
"""

import asyncio
import json
import os

import boto3

# Mangum 0.19 calls asyncio.get_event_loop(), which Python 3.14 refuses when no loop is set
# (RuntimeError: no current event loop). One loop per execution environment, reused.
asyncio.set_event_loop(asyncio.new_event_loop())


def load_secrets() -> None:
    arn = os.environ.get("RADAR_SECRET_ARN")
    if not arn:  # local runs and tests use .env instead
        return
    secret = boto3.client("secretsmanager").get_secret_value(SecretId=arn)
    os.environ.update(json.loads(secret["SecretString"]))


load_secrets()  # before importing the app: its database engine reads DATABASE_URL at import

from mangum import Mangum  # noqa: E402

from api.main import app, migrate_on_startup  # noqa: E402

# Here, once per cold start, not in FastAPI's lifespan: Mangum runs a lifespan on every request.
migrate_on_startup()
handler = Mangum(app, lifespan="off")
