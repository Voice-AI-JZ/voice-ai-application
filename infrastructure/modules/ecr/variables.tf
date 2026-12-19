variable "repositories" {
  description = "Repository names (e.g. voiceai/backend, voiceai/frontend)."
  type        = list(string)
}

variable "keep_tagged_images" {
  description = "Number of most recent tagged images kept per repository; older ones expire (rollback window)."
  type        = number
  default     = 200

  validation {
    condition     = var.keep_tagged_images >= 30
    error_message = "Keep at least 30 releases so rollbacks and in-flight promotions always find their images."
  }
}

variable "untagged_expiry_days" {
  description = "Days after which untagged images expire."
  type        = number
  default     = 14
}

variable "cross_account_reader_arns" {
  description = "IAM role ARNs in other accounts allowed to pull (the production image-promotion role). The roles must exist."
  type        = list(string)
  default     = []
}

variable "tags" {
  description = "Tags for all resources."
  type        = map(string)
  default     = {}
}

variable "force_delete" {
  description = "Delete the repositories even if they contain images (teardown only)."
  type        = bool
  default     = false
}
