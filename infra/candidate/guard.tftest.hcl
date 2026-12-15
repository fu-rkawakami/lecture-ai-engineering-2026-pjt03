mock_provider "aws" {}

variables {
  account_id = "000000000000"
  zip_path   = "main.tf"
}

run "default_closed" {
  command = plan
  assert {
    condition     = !var.enabled && var.candidate_grant == "" && aws_dynamodb_table.candidate.name == "pjt03-course-candidate"
    error_message = "The worker must start closed on a separate table."
  }
}

run "missing_grant" {
  command = plan
  variables { enabled = true }
  expect_failures = [aws_dynamodb_table.candidate]
}

run "with_digest" {
  command = plan
  variables {
    enabled         = true
    candidate_grant = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
  }
}
