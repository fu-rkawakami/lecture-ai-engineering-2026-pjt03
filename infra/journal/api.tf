resource "aws_iam_role" "read_demo" {
  name = local.name
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Principal = { Service = "lambda.amazonaws.com" }, Action = "sts:AssumeRole"
    }]
  })
}

resource "aws_cloudwatch_log_group" "preview" {
  name              = "/aws/lambda/${local.name}"
  retention_in_days = 7
}

resource "aws_iam_role_policy" "logs" {
  role = aws_iam_role.read_demo.name
  name = "own-log-streams"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"],
      Resource = "${aws_cloudwatch_log_group.preview.arn}:log-stream:*"
    }]
  })
}

resource "aws_lambda_function" "preview" {
  function_name    = local.name
  filename         = var.zip_path
  source_code_hash = filebase64sha256(var.zip_path)
  handler          = "bootstrap.web"
  role             = aws_iam_role.read_demo.arn
  runtime          = "python3.14"
  memory_size      = 512
  timeout          = 25
  environment {
    variables = {
      LOGIN     = local.login
      ISSUER    = local.issuer
      CLIENT_ID = aws_cognito_user_pool_client.browser.id
      OWNER_SUB = var.owner_enabled ? aws_cognito_user.owner.sub : "disabled"
      API_ID    = aws_apigatewayv2_api.preview.id
    }
  }
  depends_on = [aws_iam_role_policy.logs]
}

resource "aws_apigatewayv2_api" "preview" {
  name          = local.name
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_authorizer" "preview" {
  api_id           = aws_apigatewayv2_api.preview.id
  name             = local.name
  authorizer_type  = "JWT"
  identity_sources = ["$request.header.Authorization"]
  jwt_configuration {
    audience = [aws_cognito_user_pool_client.browser.id]
    issuer   = local.issuer
  }
}

resource "aws_apigatewayv2_integration" "preview" {
  api_id                 = aws_apigatewayv2_api.preview.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.preview.invoke_arn
  payload_format_version = "2.0"
  integration_method     = "POST"
}

resource "aws_apigatewayv2_route" "preview" {
  api_id               = aws_apigatewayv2_api.preview.id
  route_key            = "ANY /api/{proxy+}"
  authorization_type   = "JWT"
  authorizer_id        = aws_apigatewayv2_authorizer.preview.id
  authorization_scopes = ["openid"]
  target               = "integrations/${aws_apigatewayv2_integration.preview.id}"
}

resource "aws_lambda_permission" "preview" {
  statement_id  = "OwnerPreviewReadOnly"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.preview.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.preview.execution_arn}/$default/*/*"
}

resource "aws_apigatewayv2_stage" "preview" {
  api_id      = aws_apigatewayv2_api.preview.id
  name        = "$default"
  auto_deploy = true
  default_route_settings {
    throttling_burst_limit = 40
    throttling_rate_limit  = 8
  }
  depends_on = [aws_apigatewayv2_route.preview, aws_lambda_permission.preview]
}

resource "aws_apigatewayv2_route" "assets" {
  api_id    = aws_apigatewayv2_api.preview.id
  route_key = "$default"
  target    = "integrations/${aws_apigatewayv2_integration.preview.id}"
}
resource "aws_iam_role_policy" "read" {
  role = aws_iam_role.read_demo.name
  name = "read-journal"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["dynamodb:GetItem", "dynamodb:Query"], Resource = aws_dynamodb_table.sandbox.arn },
      { Effect = "Allow", Action = ["dynamodb:PutItem", "dynamodb:DeleteItem"], Resource = aws_dynamodb_table.sandbox.arn,
      Condition = { "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = ["OP"] } } }
    ]
  })
}

# A $default route has no method/path suffix in the invocation ARN.
resource "aws_lambda_permission" "assets" {
  statement_id  = "JournalLoginAssets"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.preview.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.preview.execution_arn}/$default/$default"
}
