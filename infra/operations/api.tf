resource "aws_apigatewayv2_api" "operations" {
  name          = local.name
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_authorizer" "cognito" {
  api_id           = aws_apigatewayv2_api.operations.id
  name             = local.name
  authorizer_type  = "JWT"
  identity_sources = ["$request.header.Authorization"]
  jwt_configuration {
    audience = [aws_cognito_user_pool_client.browser.id]
    issuer   = local.issuer
  }
}

locals {
  routes = {
    "GET /"                      = ["web", "NONE"]
    "GET /owner.json"            = ["web", "NONE"]
    "GET /icon.svg"              = ["web", "NONE"]
    "GET /_next/static/{proxy+}" = ["web", "NONE"]
    "ANY /api/{proxy+}"          = ["web", "JWT"]
    "ANY /api/admin/{proxy+}"    = ["admin", "JWT"]
    "GET /api/probe/{proxy+}"    = ["web", "AWS_IAM"]
  }
}

resource "aws_apigatewayv2_integration" "http" {
  for_each               = toset(["web", "admin"])
  api_id                 = aws_apigatewayv2_api.operations.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.runtime[each.key].invoke_arn
  payload_format_version = "2.0"
  integration_method     = "POST"
}

resource "aws_apigatewayv2_route" "http" {
  for_each             = local.routes
  api_id               = aws_apigatewayv2_api.operations.id
  route_key            = each.key
  authorization_type   = each.value[1]
  authorizer_id        = each.value[1] == "JWT" ? aws_apigatewayv2_authorizer.cognito.id : null
  authorization_scopes = each.value[1] == "JWT" ? ["openid"] : null
  target               = "integrations/${aws_apigatewayv2_integration.http[each.value[0]].id}"
}

resource "aws_lambda_permission" "http" {
  for_each      = { web = "*/*", admin = "*/api/admin/*" }
  statement_id  = "OperationsHttp"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.runtime[each.key].function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.operations.execution_arn}/$default/${each.value}"
}

resource "aws_apigatewayv2_stage" "live" {
  api_id      = aws_apigatewayv2_api.operations.id
  name        = "$default"
  auto_deploy = true
  default_route_settings {
    throttling_burst_limit = 40
    throttling_rate_limit  = 8
  }
  depends_on = [aws_apigatewayv2_route.http, aws_lambda_permission.http]
}
