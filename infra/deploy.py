# infra/deploy.py
"""Build and deploy the hosted radar.

    python -m infra.deploy          # build zip, terraform plan + apply, store the secret
    python -m infra.deploy --plan   # build and show the plan only

Needs: the packages in requirements.txt, terraform on PATH (or TERRAFORM env var),
`aws login --profile basin-radar`, and NEON_DATABASE_URL + NEON_READONLY_DB_PASSWORD in .env
(written by infra.seed_cloud_db).
BUDGET_EMAIL in .env turns on the $10/month AWS budget: email alerts, Bedrock cut off at $10.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import boto3  # imported up front: if it's missing, stop before terraform changes anything
from dotenv import dotenv_values

from infra.build_lambda import main as build_zip

TF_DIR = Path("infra/terraform")
PROFILE = os.environ.get("AWS_PROFILE", "basin-radar")
AWS = shutil.which("aws") or str(
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Amazon/AWSCLIV2/aws.exe"
)


def aws_credentials() -> dict[str, str]:
    """Short-lived keys for Terraform, which can't read `aws login` sessions itself."""
    out = subprocess.run(
        [AWS, "configure", "export-credentials", "--profile", PROFILE, "--format", "process"],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    c = json.loads(out)
    return {
        "AWS_ACCESS_KEY_ID": c["AccessKeyId"],
        "AWS_SECRET_ACCESS_KEY": c["SecretAccessKey"],
        "AWS_SESSION_TOKEN": c.get("SessionToken", ""),
    }


def terraform(*args: str, env: dict) -> str:
    exe = os.environ.get("TERRAFORM") or shutil.which("terraform") or "terraform"
    r = subprocess.run([exe, f"-chdir={TF_DIR}", *args], env=env, check=True,
                       capture_output=args[0] == "output", text=True)  # fmt: skip
    return r.stdout or ""


def store_secret(secret_arn: str, creds: dict) -> None:
    """Write the database settings into Secrets Manager (never printed, never in tf state)."""
    settings = dotenv_values(".env")
    value = {
        "DATABASE_URL": settings["NEON_DATABASE_URL"],
        "READONLY_DB_PASSWORD": settings["NEON_READONLY_DB_PASSWORD"],
    }
    sm = boto3.client(
        "secretsmanager",
        region_name="eu-north-1",
        aws_access_key_id=creds["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=creds["AWS_SECRET_ACCESS_KEY"],
        aws_session_token=creds["AWS_SESSION_TOKEN"] or None,
    )
    sm.put_secret_value(SecretId=secret_arn, SecretString=json.dumps(value))
    print("secret: database settings stored")


if __name__ == "__main__":
    build_zip()
    creds = aws_credentials()
    budget_email = dotenv_values(".env").get("BUDGET_EMAIL") or ""
    env = {**os.environ, **creds, "AWS_REGION": "eu-north-1", "TF_VAR_budget_email": budget_email}
    env.pop("AWS_PROFILE", None)  # use the exported keys, not the login profile
    terraform("init", "-input=false", "-upgrade", env=env)
    if "--plan" in sys.argv:
        terraform("plan", "-input=false", env=env)
        sys.exit()
    terraform("apply", "-input=false", "-auto-approve", env=env)
    outputs = json.loads(terraform("output", "-json", env=env))
    store_secret(outputs["secret_arn"]["value"], creds)
    print("url:", outputs["url"]["value"])
