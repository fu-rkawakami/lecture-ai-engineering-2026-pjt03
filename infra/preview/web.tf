# Only the public sign-in shell belongs in S3. The two demo pages stay in the Lambda ZIP.
resource "aws_s3_bucket" "login" {
  bucket_prefix = "pjt03-login-"
}

resource "aws_s3_bucket_public_access_block" "login" {
  bucket                  = aws_s3_bucket.login.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

locals {
  login_files = {
    "index.html" = {
      type = "text/html"
      body = templatefile("${path.module}/web/index.html.tftpl", {
        client       = aws_cognito_user_pool_client.browser.id
        login        = local.login
        api          = aws_apigatewayv2_api.preview.api_endpoint
        article_hash = filebase64sha256("${path.module}/../../src/pjt03/entrypoints/preview_assets/preview.js")
        sources_hash = filebase64sha256("${path.module}/../../src/pjt03/entrypoints/source_assets/sources.js")
      })
    }
    "login.js"  = { type = "text/javascript", body = file("${path.module}/web/login.js") }
    "login.css" = { type = "text/css", body = file("${path.module}/web/login.css") }
  }
}

resource "aws_s3_object" "login" {
  for_each               = local.login_files
  bucket                 = aws_s3_bucket.login.id
  key                    = each.key
  content                = each.value.body
  content_type           = "${each.value.type}; charset=utf-8"
  server_side_encryption = "AES256"
  cache_control          = "no-store"
  depends_on             = [aws_s3_bucket_public_access_block.login]
}

resource "aws_cloudfront_origin_access_control" "login" {
  name                              = local.name
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

data "aws_cloudfront_cache_policy" "disabled" {
  name = "Managed-CachingDisabled"
}

data "aws_cloudfront_response_headers_policy" "security" {
  name = "Managed-SecurityHeadersPolicy"
}

resource "aws_cloudfront_distribution" "login" {
  enabled             = true
  default_root_object = "index.html"
  is_ipv6_enabled     = true
  comment             = local.name
  origin {
    origin_id                = "login"
    domain_name              = aws_s3_bucket.login.bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.login.id
  }
  default_cache_behavior {
    allowed_methods            = ["GET", "HEAD"]
    cached_methods             = ["GET", "HEAD"]
    target_origin_id           = "login"
    viewer_protocol_policy     = "redirect-to-https"
    compress                   = true
    cache_policy_id            = data.aws_cloudfront_cache_policy.disabled.id
    response_headers_policy_id = data.aws_cloudfront_response_headers_policy.security.id
  }
  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }
  viewer_certificate {
    cloudfront_default_certificate = true
  }
}

resource "aws_s3_bucket_policy" "login" {
  bucket = aws_s3_bucket.login.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "cloudfront.amazonaws.com" }
      Action    = "s3:GetObject"
      Resource  = [for name in keys(local.login_files) : "${aws_s3_bucket.login.arn}/${name}"]
      Condition = { StringEquals = { "AWS:SourceArn" = aws_cloudfront_distribution.login.arn } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.login]
}
