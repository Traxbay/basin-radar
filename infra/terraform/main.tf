# infra/terraform/main.tf
# The hosted radar: FastAPI on Lambda (python3.14, arm64) behind an API Gateway HTTP API,
# answering with Amazon Bedrock and reading the Neon database. Everything in eu-north-1:
# this AWS project may not create Regional resources in any other Region.
#
# Deploy with `python -m infra.deploy` (builds the zip, applies this, stores the secret).

terraform {
  required_version = ">= 1.9"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 6.0" }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { project = "basin-radar" }
  }
}

variable "region" {
  type    = string
  default = "eu-north-1"
}

variable "bedrock_model" {
  type    = string
  default = "qwen.qwen3-32b-v1:0" # in-Region on-demand; won the bake-off with Nova Lite
}

variable "bedrock_embed_model" {
  type    = string
  default = "amazon.titan-embed-text-v2:0" # 1024-d, matches chunks.embedding in Neon
}

variable "throttle_rate" {
  description = "Steady requests/second for the whole API: caps Bedrock spend if the URL is abused."
  type        = number
  default     = 2
}

variable "throttle_burst" {
  type    = number
  default = 10
}

variable "budget_email" {
  description = "Where cost alerts and the 5xx alarm go (BUDGET_EMAIL in .env); empty = neither."
  type        = string
  default     = ""
}

variable "budget_usd" {
  type    = number
  default = 10
}

locals {
  name = "basin-radar-api"
}

# ---------- Secret: database URL and read-only password ----------
# Terraform creates only the container. The value is written by infra/deploy.py from .env,
# so the database password never lands in Terraform state.
resource "aws_secretsmanager_secret" "app" {
  name                    = "basin-radar/app"
  description             = "DATABASE_URL and READONLY_DB_PASSWORD for the radar API"
  recovery_window_in_days = 7
}

# ---------- Execution role: logs, the two Bedrock models, the secret ----------
resource "aws_iam_role" "lambda" {
  name = "${local.name}-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "lambda" {
  name = "least-privilege"
  role = aws_iam_role.lambda.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "Logs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.lambda.arn}:*"
      },
      {
        Sid    = "InvokeTheTwoModelsOnly"
        Effect = "Allow"
        Action = ["bedrock:InvokeModel"] # Converse is authorized as InvokeModel
        Resource = [
          "arn:aws:bedrock:${var.region}::foundation-model/${var.bedrock_model}",
          "arn:aws:bedrock:${var.region}::foundation-model/${var.bedrock_embed_model}",
        ]
      },
      {
        Sid      = "ReadOwnSecret"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = aws_secretsmanager_secret.app.arn
      },
    ]
  })
}

# ---------- Function ----------
resource "aws_cloudwatch_log_group" "lambda" {
  name              = "/aws/lambda/${local.name}"
  retention_in_days = 7 # no silent log-storage creep
}

resource "aws_lambda_function" "api" {
  function_name    = local.name
  role             = aws_iam_role.lambda.arn
  runtime          = "python3.14"
  architectures    = ["arm64"]
  handler          = "api.lambda_handler.handler"
  filename         = "${path.module}/../../dist/lambda.zip"
  source_code_hash = filebase64sha256("${path.module}/../../dist/lambda.zip")
  memory_size      = 1024 # more memory = more CPU: faster cold starts for the FastAPI import
  timeout          = 29   # API Gateway HTTP API stops waiting at 30 s

  environment {
    variables = {
      AI_PROVIDER         = "bedrock"
      BEDROCK_MODEL       = var.bedrock_model
      BEDROCK_EMBED_MODEL = var.bedrock_embed_model
      RADAR_SECRET_ARN    = aws_secretsmanager_secret.app.arn
    }
  }

  depends_on = [aws_cloudwatch_log_group.lambda, aws_iam_role_policy.lambda]
}

# ---------- HTTP API ----------
resource "aws_apigatewayv2_api" "http" {
  name          = local.name
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_integration" "lambda" {
  api_id                 = aws_apigatewayv2_api.http.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.api.invoke_arn
  payload_format_version = "2.0"
  timeout_milliseconds   = 29000
}

resource "aws_apigatewayv2_route" "all" {
  api_id    = aws_apigatewayv2_api.http.id
  route_key = "$default" # FastAPI does the routing: /, /ask, /health, /metrics, /graphql
  target    = "integrations/${aws_apigatewayv2_integration.lambda.id}"
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.http.id
  name        = "$default"
  auto_deploy = true
  default_route_settings {
    throttling_rate_limit  = var.throttle_rate
    throttling_burst_limit = var.throttle_burst
  }
}

resource "aws_lambda_permission" "apigw" {
  statement_id  = "AllowHttpApiInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.api.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.http.execution_arn}/*/*" # this API only
}

# ---------- CI deployer: GitHub Actions uploads new code, nothing else ----------
# The project's managed SCP denies iam:*Provider*, so GitHub OIDC is impossible here; a
# key that can only replace this one function's code is the next-narrowest option.
# The key itself is made by infra/ci_key.py straight into a GitHub secret, never into tf state.
resource "aws_iam_user" "ci" {
  name = "basin-radar-ci"
}

resource "aws_iam_user_policy" "ci" {
  name = "update-radar-code-only"
  user = aws_iam_user.ci.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "UpdateThisFunctionsCode"
      Effect   = "Allow"
      Action   = ["lambda:UpdateFunctionCode", "lambda:GetFunction", "lambda:GetFunctionConfiguration"]
      Resource = aws_lambda_function.api.arn
    }]
  })
}

# ---------- Monthly budget: emails at $8 and forecast $10, cuts off Bedrock at $10 ----------
# AWS updates billing data a few times a day, so spend can pass $10 before the cut-off runs.
resource "aws_budgets_budget" "monthly" {
  count        = var.budget_email == "" ? 0 : 1
  name         = "basin-radar-monthly"
  budget_type  = "COST"
  limit_amount = var.budget_usd
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.budget_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.budget_email]
  }
}

# At $10 actual spend, Budgets attaches this deny to the Lambda's role: /ask stops calling the
# paid models (it answers 502), the page, /health and exact well lookups keep working.
# It stays until reversed: Budgets console > this budget > Action history > Reverse.
resource "aws_iam_policy" "budget_stop" {
  name = "${local.name}-budget-stop"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Deny"
      Action   = ["bedrock:InvokeModel*"]
      Resource = "*"
    }]
  })
}

resource "aws_iam_role" "budget_action" {
  name = "${local.name}-budget-action"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "budgets.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "budget_action" {
  name = "attach-stop-policy-to-lambda-role"
  role = aws_iam_role.budget_action.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = ["iam:AttachRolePolicy", "iam:DetachRolePolicy"]
      Resource  = aws_iam_role.lambda.arn
      Condition = { ArnEquals = { "iam:PolicyARN" = aws_iam_policy.budget_stop.arn } }
    }]
  })
}

resource "aws_budgets_budget_action" "stop" {
  count              = var.budget_email == "" ? 0 : 1
  budget_name        = aws_budgets_budget.monthly[0].name
  action_type        = "APPLY_IAM_POLICY"
  approval_model     = "AUTOMATIC"
  notification_type  = "ACTUAL"
  execution_role_arn = aws_iam_role.budget_action.arn

  action_threshold {
    action_threshold_type  = "ABSOLUTE_VALUE"
    action_threshold_value = var.budget_usd
  }

  definition {
    iam_action_definition {
      policy_arn = aws_iam_policy.budget_stop.arn
      roles      = [aws_iam_role.lambda.name]
    }
  }

  subscriber {
    address           = var.budget_email
    subscription_type = "EMAIL"
  }

  depends_on = [aws_iam_role_policy.budget_action]
}

# ---------- 5xx alarm: an email when the API fails (docs/postmortem-2026-12-19.md) ----------
# The 19 Dec outage returned 500s for 4 days with every deploy green. This emails at the first
# 5xx in a 5-minute window, and again once a window passes without one. The address must click
# the confirmation link AWS sends before any alarm email arrives. Test it end to end:
#   aws cloudwatch set-alarm-state --alarm-name basin-radar-api-5xx --state-value ALARM \
#     --state-reason test --region eu-north-1 --profile basin-radar
resource "aws_sns_topic" "alerts" {
  count = var.budget_email == "" ? 0 : 1
  name  = "${local.name}-alerts"
}

resource "aws_sns_topic_subscription" "alerts_email" {
  count     = var.budget_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alerts[0].arn
  protocol  = "email"
  endpoint  = var.budget_email
}

resource "aws_cloudwatch_metric_alarm" "api_5xx" {
  count               = var.budget_email == "" ? 0 : 1
  alarm_name          = "${local.name}-5xx"
  alarm_description   = "The API returned a 5xx. Find it: python -m ingest.trace --cloud --bad (docs/runbook-bad-answer.md)"
  namespace           = "AWS/ApiGateway"
  metric_name         = "5xx" # HTTP APIs; REST APIs call it 5XXError
  dimensions          = { ApiId = aws_apigatewayv2_api.http.id }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching" # no traffic is not an outage
  alarm_actions       = [aws_sns_topic.alerts[0].arn]
  ok_actions          = [aws_sns_topic.alerts[0].arn]
}

output "url" {
  value = aws_apigatewayv2_stage.default.invoke_url
}

output "secret_arn" {
  value = aws_secretsmanager_secret.app.arn
}

output "function_name" {
  value = aws_lambda_function.api.function_name
}
