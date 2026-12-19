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
  description = "State bucket of this account (reads the foundation and platform layers' outputs)."
  type        = string
}

variable "public_host" {
  description = "Public hostname of the production environment."
  type        = string
}

variable "route53_zone_id" {
  description = "Route 53 hosted zone of public_host; null = create the certificate validation and DNS records by hand."
  type        = string
  default     = null
}

variable "create_dns_record" {
  description = "Create the alias record to the ALB (after the first Argo CD sync created it)."
  type        = bool
  default     = false
}

variable "smoke_account_email" {
  description = "E-mail of the synthetic monitoring account of production."
  type        = string
}

variable "secret_versions" {
  description = "Increase a counter to rotate that generated secret (docs/aws/runbooks.md, secret rotation)."
  type = object({
    app               = number
    database_app      = number
    database_migrator = number
    redis             = number
    smoke             = number
  })
  default = { app = 1, database_app = 1, database_migrator = 1, redis = 1, smoke = 1 }
}

variable "alarm_emails" {
  description = "Recipients of the production CloudWatch alarms."
  type        = list(string)
  default     = []
}

variable "break_glass_role_arns" {
  description = "Administrator roles allowed to access document objects (wildcards allowed)."
  type        = list(string)
  default     = []
}

variable "allow_destroy" {
  description = "Teardown switch. Apply once with true (protections off, buckets/repositories emptied on destroy, secrets deleted without recovery window), then run the destroy. Keep false otherwise."
  type        = bool
  default     = false
}
