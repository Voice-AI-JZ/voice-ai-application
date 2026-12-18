variable "aws_region" {
  description = "AWS region of the account's resources."
  type        = string
  default     = "eu-central-1"
}

variable "aws_account_id" {
  description = "The production AWS account id; Terraform refuses to touch any other account."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "aws_account_id must be a 12-digit AWS account id."
  }
}

variable "assume_role_arn" {
  description = "Role to assume (e.g. the account's terraform-apply role when running locally); null = use the caller's credentials."
  type        = string
  default     = null
}

variable "extra_tags" {
  description = "Additional tags for every resource."
  type        = map(string)
  default     = {}
}

variable "github_owner" {
  description = "GitHub organisation/user owning the repositories."
  type        = string
}

variable "infrastructure_repository" {
  description = "Name of the infrastructure repository."
  type        = string
  default     = "voiceai-infrastructure"
}

variable "allow_pull_request_plans" {
  description = "Allow pull-request workflows to assume the plan role (production: keep false; plans run in the protected production-plan environment)."
  type        = bool
  default     = false
}
