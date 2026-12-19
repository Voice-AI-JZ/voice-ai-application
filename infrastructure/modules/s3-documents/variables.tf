variable "bucket_name" {
  description = "Globally unique bucket name (e.g. voiceai-dev-documents-<account id>)."
  type        = string
}

variable "workload_role_arns" {
  description = "Pod Identity roles of the environment's workloads that may read/write objects (api, ingestion, dispatcher)."
  type        = list(string)
}

variable "admin_role_arns" {
  description = "Break-glass/administrator role ARNs (wildcards allowed, e.g. arn:aws:iam::<acct>:role/aws-reserved/sso.amazonaws.com/*AdministratorAccess*)."
  type        = list(string)
  default     = []
}

variable "noncurrent_version_days" {
  description = "Days a deleted or overwritten object version stays recoverable."
  type        = number
  default     = 30
}

variable "tags" {
  description = "Tags for all resources."
  type        = map(string)
  default     = {}
}

variable "force_destroy" {
  description = "Delete every object and object version when the bucket is destroyed (teardown only)."
  type        = bool
  default     = false
}
