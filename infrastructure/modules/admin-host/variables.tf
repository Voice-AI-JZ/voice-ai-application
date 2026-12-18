variable "name" {
  description = "Name prefix (e.g. voiceai-nonprod)."
  type        = string
}

variable "purpose" {
  description = "admin (operators) or runner (GitHub Actions self-hosted runner)."
  type        = string

  validation {
    condition     = contains(["admin", "runner"], var.purpose)
    error_message = "purpose must be admin or runner."
  }
}

variable "vpc_id" {
  description = "VPC id."
  type        = string
}

variable "vpc_cidr" {
  description = "VPC CIDR (DNS resolver egress)."
  type        = string
}

variable "subnet_id" {
  description = "Private subnet for the instance."
  type        = string
}

variable "database_subnet_cidrs" {
  description = "Database subnets the admin host may reach on 5432 (db-bootstrap)."
  type        = list(string)
  default     = []
}

variable "instance_type" {
  description = "Instance type."
  type        = string
  default     = "t3.small"
}

variable "disk_size_gb" {
  description = "Root volume size."
  type        = number
  default     = 30
}

variable "extra_policy_json" {
  description = "Additional IAM policy for the instance role (admin: read database bootstrap secrets). null = none."
  type        = string
  default     = null
}

variable "kubectl_version" {
  description = "kubectl version installed by user data (match the cluster minor version)."
  type        = string
}

variable "helm_version" {
  description = "Helm version installed by user data."
  type        = string
}

variable "terraform_version" {
  description = "Terraform version installed by user data (match required_version of the roots)."
  type        = string
}

variable "tags" {
  description = "Tags for all resources."
  type        = map(string)
  default     = {}
}
