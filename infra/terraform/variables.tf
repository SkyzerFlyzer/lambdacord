variable "aws_region" {
  description = "AWS region for all Lambda functions."
  type        = string
  default     = "us-east-1"
}

variable "project_name" {
  description = "Prefix used for IAM resources and optional tags."
  type        = string
  default     = "lambdacord-bot"

  validation {
    condition     = length(var.project_name) <= 23
    error_message = "project_name must be at most 23 characters so generated IAM role names stay within the 64-character AWS limit."
  }
}

variable "billing_alert_email" {
  description = "Email address for free-tier billing alerts. Leave empty to disable the optional topic and budget."
  type        = string
  default     = ""
}

variable "discord_public_key" {
  description = "Discord application public key used to verify interaction signatures."
  type        = string
  sensitive   = true
}

variable "lambda_architecture" {
  description = "Lambda architecture. Must match the built zip artifacts."
  type        = string
  default     = "arm64"

  validation {
    condition     = contains(["arm64", "x86_64"], var.lambda_architecture)
    error_message = "lambda_architecture must be arm64 or x86_64."
  }
}

variable "lambda_runtime" {
  description = "Custom runtime used by the packaged C++ Lambda functions."
  type        = string
  default     = "provided.al2023"
}

variable "router_lambda_memory_size" {
  description = "Memory size in MB for routing Lambdas."
  type        = number
  default     = 256
}

variable "router_lambda_timeout" {
  description = "Timeout in seconds for routing Lambdas."
  type        = number
  default     = 10
}

variable "ingress_lambda_memory_size" {
  description = "Memory size in MB for the Discord ingress Lambda."
  type        = number
  default     = 512
}

variable "ingress_lambda_timeout" {
  description = "Timeout in seconds for the Discord ingress Lambda."
  type        = number
  default     = 3
}

variable "ingress_reserved_concurrency" {
  description = "Reserved concurrency for the Discord ingress Lambda. Null leaves concurrency unreserved."
  type        = number
  default     = null
}

variable "log_retention_days" {
  description = "CloudWatch Logs retention period for framework Lambda logs."
  type        = number
  default     = 30
}

variable "worker_lambda_memory_size" {
  description = "Memory size in MB for downstream worker Lambdas."
  type        = number
  default     = 256
}

variable "worker_lambda_timeout" {
  description = "Timeout in seconds for downstream worker Lambdas."
  type        = number
  default     = 30
}

variable "discord_idempotency_table_enabled" {
  description = "Create the optional DynamoDB table backing durable interaction dedup (Phase 5 / AD-9). When false (default) no table is created and the table outputs are null/empty."
  type        = bool
  default     = false
}

variable "tags" {
  description = "Tags applied to supported resources."
  type        = map(string)
  default     = {}
}

variable "discord_idempotency_read_capacity" {
  description = "Provisioned read capacity for the Discord idempotency table."
  type        = number
  default     = 1

  validation {
    condition     = var.discord_idempotency_read_capacity >= 1 && floor(var.discord_idempotency_read_capacity) == var.discord_idempotency_read_capacity
    error_message = "discord_idempotency_read_capacity must be a positive integer."
  }
}

variable "discord_idempotency_write_capacity" {
  description = "Provisioned write capacity for the Discord idempotency table."
  type        = number
  default     = 1

  validation {
    condition     = var.discord_idempotency_write_capacity >= 1 && floor(var.discord_idempotency_write_capacity) == var.discord_idempotency_write_capacity
    error_message = "discord_idempotency_write_capacity must be a positive integer."
  }
}
