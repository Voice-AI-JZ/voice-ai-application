variable "account_group" {
  description = "nonprod or production."
  type        = string

  validation {
    condition     = contains(["nonprod", "production"], var.account_group)
    error_message = "account_group must be nonprod or production."
  }
}

variable "aws_region" {
  description = "Region of the account's resources (used in KMS ViaService conditions)."
  type        = string
}

variable "state_bucket_name" {
  description = "State bucket name; default voiceai-<account_group>-tfstate-<account id> (globally unique)."
  type        = string
  default     = null
}

variable "github_owner" {
  description = "GitHub organisation or user that owns the repositories."
  type        = string
}

variable "infrastructure_repository" {
  description = "Name of the infrastructure repository (whose workflows run Terraform)."
  type        = string
}

variable "allow_pull_request_plans" {
  description = "Let pull-request workflows of the infrastructure repository assume the plan role (non-prod only)."
  type        = bool
  default     = false
}

variable "tags" {
  description = "Tags for all resources."
  type        = map(string)
  default     = {}
}
