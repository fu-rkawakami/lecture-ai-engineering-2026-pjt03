resource "aws_cognito_user_pool" "operations" {
  name                     = local.name
  user_pool_tier           = "LITE"
  alias_attributes         = ["email"]
  auto_verified_attributes = ["email"]

  admin_create_user_config {
    allow_admin_create_user_only = true
    invite_message_template {
      email_subject = "AIE Journal 初回ログイン"
      email_message = "PJT03 のログイン名は {username} です。仮パスワードは {####} です。初回ログイン時に新しいパスワードを設定してください。"
      sms_message   = "PJT03 {username} {####}"
    }
  }
  password_policy {
    minimum_length                   = 12
    require_lowercase                = true
    require_uppercase                = true
    require_numbers                  = true
    require_symbols                  = true
    temporary_password_validity_days = 7
  }
  account_recovery_setting {
    recovery_mechanism {
      name     = "verified_email"
      priority = 1
    }
  }
  user_attribute_update_settings {
    attributes_require_verification_before_update = ["email"]
  }
}

resource "aws_cognito_user_pool_domain" "login" {
  domain                = "pjt03-${substr(sha256(aws_cognito_user_pool.operations.id), 0, 20)}"
  user_pool_id          = aws_cognito_user_pool.operations.id
  managed_login_version = 1
}

resource "aws_cognito_user_pool_client" "browser" {
  name                                 = local.name
  user_pool_id                         = aws_cognito_user_pool.operations.id
  generate_secret                      = false
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid"]
  supported_identity_providers         = ["COGNITO"]
  prevent_user_existence_errors        = "ENABLED"
  enable_token_revocation              = true
  callback_urls                        = ["${local.url}/"]
  logout_urls                          = ["${local.url}/"]
  explicit_auth_flows                  = ["ALLOW_USER_SRP_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]
  access_token_validity                = 15
  id_token_validity                    = 15
  refresh_token_validity               = 1
  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "hours"
  }
}

# Management is by a single verified sub; trial enrollment is kept in DynamoDB.
# Membership here is explicit and reserved for regular (non-trial) readers.
resource "aws_cognito_user_group" "readers" {
  name         = "readers"
  user_pool_id = aws_cognito_user_pool.operations.id
}
