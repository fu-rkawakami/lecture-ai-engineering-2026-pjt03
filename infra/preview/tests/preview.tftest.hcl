# No AWS credentials or live infrastructure. Only plan the separate preview root.
mock_provider "aws" {}

variables {
  account_id  = "000000000000"
  owner_email = "owner@example.test"
}

run "owner_only" {
  command = plan
  assert {
    condition = (
      aws_cognito_user_pool.preview.admin_create_user_config[0].allow_admin_create_user_only &&
      !aws_cognito_user_pool_client.browser.generate_secret &&
      one(aws_cognito_user_pool_client.browser.allowed_oauth_flows) == "code" &&
      aws_cognito_user_pool_client.browser.access_token_validity == 15 &&
      aws_cognito_user_pool_client.browser.token_validity_units[0].access_token == "minutes" &&
      aws_cognito_user_pool_client.browser.id_token_validity == 15 &&
      aws_cognito_user_pool_client.browser.token_validity_units[0].id_token == "minutes"
    )
    error_message = "Browser login must use code flow, no client secret, no self registration."
  }
  assert {
    condition = (
      aws_apigatewayv2_route.preview.authorization_type == "JWT" &&
      one(aws_apigatewayv2_route.preview.authorization_scopes) == "openid" &&
      aws_apigatewayv2_route.preview.route_key == "GET /preview/{page}" &&
      length(aws_apigatewayv2_api.preview.cors_configuration[0].allow_origins) == 1
    )
    error_message = "Only the protected GET route and one allowed origin are expected."
  }
  assert {
    condition = (
      keys(aws_s3_object.login) == ["index.html", "login.css", "login.js"] &&
      aws_s3_bucket_public_access_block.login.block_public_policy &&
      aws_s3_bucket_public_access_block.login.block_public_acls &&
      aws_s3_bucket_public_access_block.login.ignore_public_acls &&
      aws_s3_bucket_public_access_block.login.restrict_public_buckets
    )
    error_message = "Only the login files may be placed in private S3."
  }
}

run "deny_existing_token" {
  command = plan
  variables { owner_enabled = false }
  assert {
    condition = (
      !aws_cognito_user.owner.enabled &&
      aws_lambda_function.preview.environment[0].variables["OWNER_SUB"] == "disabled"
    )
    error_message = "Disabling the owner must also reject already issued tokens at the API."
  }
}

run "reject_multiple_addresses" {
  command = plan
  variables { owner_email = "a@example.test,b@example.test" }
  expect_failures = [var.owner_email]
}
