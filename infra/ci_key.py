"""Give GitHub Actions a fresh access key for the basin-radar-ci user (create or rotate).

    python -m infra.ci_key

The new key goes straight from AWS into the repo's GitHub secrets (never printed or saved),
then any older keys are deleted. Needs `aws login --profile basin-radar` and `gh auth login`.
"""

import json
import subprocess

from infra.deploy import AWS, PROFILE

USER = "basin-radar-ci"


def aws(*args: str) -> dict:
    out = subprocess.run([AWS, "iam", *args, "--user-name", USER, "--profile", PROFILE],
                         check=True, capture_output=True, text=True).stdout  # fmt: skip
    return json.loads(out) if out.strip() else {}


def gh_secret(name: str, value: str) -> None:
    subprocess.run(["gh", "secret", "set", name], input=value, check=True, text=True)


if __name__ == "__main__":
    old = [k["AccessKeyId"] for k in aws("list-access-keys")["AccessKeyMetadata"]]
    key = aws("create-access-key")["AccessKey"]
    gh_secret("AWS_ACCESS_KEY_ID", key["AccessKeyId"])
    gh_secret("AWS_SECRET_ACCESS_KEY", key["SecretAccessKey"])
    for key_id in old:
        aws("delete-access-key", "--access-key-id", key_id)
    print(f"GitHub secrets updated; {len(old)} old key(s) deleted")
