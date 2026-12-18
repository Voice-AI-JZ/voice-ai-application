variable "name" {
  description = "Cluster name (e.g. voiceai-nonprod)."
  type        = string
}

variable "kubernetes_version" {
  description = "EKS Kubernetes minor version (in EKS standard support; 1.37 when this was written)."
  type        = string
}

variable "vpc_id" {
  description = "VPC id."
  type        = string
}

variable "private_subnet_ids" {
  description = "Private subnets for nodes and the control-plane ENIs."
  type        = list(string)
}

variable "endpoint_public_access" {
  description = "Expose the Kubernetes API endpoint publicly (CIDR-restricted). Keep false in production."
  type        = bool
  default     = false
}

variable "endpoint_public_access_cidrs" {
  description = "CIDRs allowed to reach a public API endpoint (only used when endpoint_public_access is true)."
  type        = list(string)
  default     = []

  validation {
    condition     = !contains(var.endpoint_public_access_cidrs, "0.0.0.0/0")
    error_message = "Never open the Kubernetes API to 0.0.0.0/0."
  }
}

variable "api_access_security_group_ids" {
  description = "Security groups (admin host, CI runner) allowed to reach the private API endpoint on 443."
  type        = list(string)
  default     = []
}

variable "cluster_admin_role_arns" {
  description = "IAM roles with cluster-admin access (platform Terraform apply role, admin host, break-glass SSO role)."
  type        = list(string)
}

variable "cluster_viewer_role_arns" {
  description = "IAM roles with cluster-wide read access including Secrets (the platform layer's Terraform plan role)."
  type        = list(string)
  default     = []
}

variable "namespace_viewer_role_arns" {
  description = "IAM roles with read-only access to the application namespaces (deployment verification, developers)."
  type        = list(string)
  default     = []
}

variable "application_namespaces" {
  description = "Namespaces the viewer roles may read (dev, qa, staging or production)."
  type        = list(string)
}

variable "node_groups" {
  description = "Managed node groups. Cluster Autoscaler scales between min_size and max_size."
  type = map(object({
    instance_types = list(string)
    capacity_type  = optional(string, "ON_DEMAND")
    min_size       = number
    max_size       = number
    desired_size   = number
    disk_size_gb   = optional(number, 50)
    labels         = optional(map(string), {})
  }))
}

variable "control_plane_log_retention_days" {
  description = "CloudWatch retention of control-plane logs (api, audit, authenticator)."
  type        = number
  default     = 90
}

variable "deletion_protection" {
  description = "Protect the cluster from deletion (production)."
  type        = bool
  default     = false
}

variable "tags" {
  description = "Tags for all resources."
  type        = map(string)
  default     = {}
}
