variable "aws_region" {
  description = "AWS region of the account's resources."
  type        = string
  default     = "eu-central-1"
}

variable "aws_account_id" {
  description = "The nonprod AWS account id; Terraform refuses to touch any other account."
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

variable "application_repository" {
  description = "Name (without owner) of the application repository whose release workflow builds the images. It is part of the exact OIDC subject of the image-build role, so it has no default: a wrong name only shows up as AccessDenied in the release workflow."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9._-]+$", var.application_repository))
    error_message = "application_repository is the repository name only (no owner, no URL)."
  }
}

variable "gitops_repository" {
  description = "Non-production GitOps repository (its verification workflows read the cluster)."
  type        = string
  default     = "voiceai-gitops-nonprod"
}

variable "vpc_cidr" {
  description = "VPC CIDR."
  type        = string
  default     = "10.10.0.0/16"
}

variable "azs" {
  description = "Availability Zones."
  type        = list(string)
  default     = ["eu-central-1a", "eu-central-1b", "eu-central-1c"]
}

variable "public_subnets" {
  description = "Public subnets (ALBs, NAT)."
  type        = list(string)
  default     = ["10.10.0.0/22", "10.10.4.0/22", "10.10.8.0/22"]
}

variable "database_subnets" {
  description = "Database subnets (RDS, ElastiCache of dev, qa and staging)."
  type        = list(string)
  default     = ["10.10.16.0/22", "10.10.20.0/22", "10.10.24.0/22"]
}

variable "private_subnets" {
  description = "Private subnets (nodes and pod IPs of all three environments)."
  type        = list(string)
  default     = ["10.10.32.0/19", "10.10.64.0/19", "10.10.96.0/19"]
}

variable "interface_endpoints" {
  description = "Interface VPC endpoints (cost per AZ-hour). Non-prod default: none; NAT carries AWS API traffic."
  type        = list(string)
  default     = []
}

variable "kubernetes_version" {
  description = "EKS Kubernetes version."
  type        = string
  default     = "1.37"
}

variable "endpoint_public_access" {
  description = "Allow-listed public API endpoint (convenience for non-prod; default private only)."
  type        = bool
  default     = false
}

variable "endpoint_public_access_cidrs" {
  description = "CIDRs for the public API endpoint when enabled."
  type        = list(string)
  default     = []
}

variable "node_groups" {
  description = "Managed node groups (cost profile: on-demand general purpose, scaled by Cluster Autoscaler)."
  type = map(object({
    instance_types = list(string)
    capacity_type  = optional(string, "ON_DEMAND")
    min_size       = number
    max_size       = number
    desired_size   = number
    disk_size_gb   = optional(number, 50)
    labels         = optional(map(string), {})
  }))
  default = {
    general = {
      instance_types = ["m6i.large", "m7i.large"]
      min_size       = 2
      max_size       = 6
      desired_size   = 3
    }
  }
}

variable "break_glass_admin_role_arns" {
  description = "Administrator roles (e.g. an IAM Identity Center admin role) with cluster-admin access."
  type        = list(string)
  default     = []
}

variable "viewer_role_arns" {
  description = "Roles with read-only access to the dev, qa and staging namespaces (developers)."
  type        = list(string)
  default     = []
}

variable "production_promotion_role_arns" {
  description = "Production image-promotion role(s) allowed to pull from non-prod ECR (apply after production foundation exists)."
  type        = list(string)
  default     = []
}

variable "tool_versions" {
  description = "Versions installed on the admin host and CI runner."
  type = object({
    kubectl   = string
    helm      = string
    terraform = string
  })
  default = {
    kubectl   = "1.37.0"
    helm      = "4.1.3"
    terraform = "1.17.3"
  }
}

variable "monthly_budget_usd" {
  description = "Monthly cost budget of the non-prod account."
  type        = number
  default     = 1500
}

variable "budget_alert_emails" {
  description = "Recipients of budget alerts."
  type        = list(string)
}

variable "allow_destroy" {
  description = "Teardown switch. Apply once with true (protections off, buckets/repositories emptied on destroy, secrets deleted without recovery window), then run the destroy. Keep false otherwise."
  type        = bool
  default     = false
}
