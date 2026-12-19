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

variable "state_bucket" {
  description = "State bucket of this account (reads the foundation layer's outputs)."
  type        = string
}

variable "gitops_repository_url" {
  description = "HTTPS URL of the production GitOps repository, e.g. https://github.com/<owner>/voiceai-gitops-production.git"
  type        = string
}

variable "allow_destroy" {
  description = "Teardown switch. Apply once with true (protections off, buckets/repositories emptied on destroy, secrets deleted without recovery window), then run the destroy. Keep false otherwise."
  type        = bool
  default     = false
}
