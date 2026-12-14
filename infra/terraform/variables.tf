variable "account_id" {
  description = "Target AWS account ID enforced via allowed_account_ids."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "account_id must be a 12-digit AWS account ID."
  }
}

variable "region" {
  description = "Target AWS region. Must be us-east-1."
  type        = string
  nullable    = false

  validation {
    condition     = var.region == "us-east-1"
    error_message = "region must be us-east-1."
  }
}

variable "role_mode" {
  description = "IAM role provisioning mode. Only \"managed\" is supported in this first scope."
  type        = string
  nullable    = false

  validation {
    condition     = var.role_mode == "managed"
    error_message = "Only role_mode = \"managed\" is supported in this first scope."
  }
}

variable "zip_path" {
  description = "Absolute path to the pre-built Lambda deployment ZIP package."
  type        = string
  nullable    = false

  validation {
    condition = (
      startswith(var.zip_path, "/") &&
      !endswith(var.zip_path, "/") &&
      var.zip_path == trimspace(var.zip_path) &&
      !can(regex("[\\r\\n]", var.zip_path)) &&
      !can(regex("(^|/)\\.\\.($|/)", var.zip_path))
    )
    error_message = "zip_path must be a clean absolute file path."
  }
}

variable "code_rev" {
  description = "Code revision digest (40- or 64-character lowercase hex)."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^([0-9a-f]{40}|[0-9a-f]{64})$", var.code_rev))
    error_message = "code_rev must be a 40- or 64-character lowercase hexadecimal digest."
  }
}

variable "dependency_hash" {
  description = "Dependency lock hash (64-character lowercase hex SHA-256)."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.dependency_hash))
    error_message = "dependency_hash must be a 64-character lowercase hexadecimal SHA-256 digest."
  }
}

variable "observe_manifest" {
  description = "Compact JSON observation manifest passed to PJT03_OBSERVE_MANIFEST. Must not contain secrets."
  type        = string
  nullable    = false

  validation {
    condition = (
      can(jsondecode(var.observe_manifest)) &&
      var.observe_manifest == trimspace(var.observe_manifest) &&
      !can(regex("[\\r\\n\\t]", var.observe_manifest)) &&
      (startswith(var.observe_manifest, "{") || startswith(var.observe_manifest, "["))
    )
    error_message = "observe_manifest must be a valid single-line compact JSON object or array."
  }
}

variable "fetch_enabled" {
  description = "Whether real RSS fetching is enabled in the collector Lambda."
  type        = bool
  default     = false
  nullable    = false
}

variable "enable_schedule" {
  description = "Whether the EventBridge Scheduler schedule is enabled. Requires fetch_enabled = true."
  type        = bool
  default     = false
  nullable    = false

  validation {
    condition     = !var.enable_schedule || var.fetch_enabled
    error_message = "enable_schedule can only be true when fetch_enabled is true."
  }
}

variable "provision_materials_table" {
  description = "Whether to provision the isolated DynamoDB table for approved observation materials. Managed separately from materials_policy so disabling consent does not destroy stored materials."
  type        = bool
  default     = false
  nullable    = false
}

variable "materials_policy" {
  description = "Optional opt-in consent policy ID passed to PJT03_MATERIALS_POLICY. Empty string keeps metadata-only collection; only \"arxiv-cs-cl-abstract-20261214\" is accepted when enabled."
  type        = string
  default     = ""
  nullable    = false

  validation {
    condition     = var.materials_policy == "" || var.materials_policy == "arxiv-cs-cl-abstract-20261214"
    error_message = "materials_policy must be empty or \"arxiv-cs-cl-abstract-20261214\"."
  }

  validation {
    condition     = var.materials_policy == "" || var.provision_materials_table
    error_message = "materials_policy can only be enabled when provision_materials_table is true."
  }
}
