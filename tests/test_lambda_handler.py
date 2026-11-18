"""The Lambda entry point, called the way API Gateway HTTP API calls it (payload v2)."""

import json
import subprocess
import sys


def http_api_event(method: str, path: str, body: dict | None = None) -> dict:
    return {
        "version": "2.0",
        "routeKey": "$default",
        "rawPath": path,
        "rawQueryString": "",
        "headers": {"host": "example.execute-api.eu-north-1.amazonaws.com",
                    "content-type": "application/json"},
        "requestContext": {
            "http": {"method": method, "path": path, "protocol": "HTTP/1.1",
                     "sourceIp": "203.0.113.1", "userAgent": "pytest"},
            "stage": "$default",
            "requestId": "test",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }  # fmt: skip


def invoke(event: dict) -> dict:
    """Import the handler and call it in a fresh interpreter, as Lambda does.

    In-process, pytest's own event loop would hide the bug this guards against: Mangum 0.19
    on Python 3.14 failed every request with "There is no current event loop".
    """
    code = (
        "import json, sys; from api.lambda_handler import handler; "
        "print(json.dumps(handler(json.loads(sys.stdin.read()), None)))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], input=json.dumps(event),
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    return json.loads(out.strip().splitlines()[-1])


def test_handler_serves_health_and_validation_errors():
    ok = invoke(http_api_event("GET", "/health"))
    assert ok["statusCode"] == 200 and json.loads(ok["body"]) == {"status": "ok"}
    bad = invoke(http_api_event("POST", "/ask", {"question": "   "}))
    assert bad["statusCode"] == 400
