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

variable "gitops_repository" {
  description = "Production GitOps repository (promotion and verification workflows)."
  type        = string
  default     = "voiceai-gitops-production"
}

variable "vpc_cidr" {
  description = "VPC CIDR."
  type        = string
  default     = "10.20.0.0/16"
}

variable "azs" {
  description = "Availability Zones."
  type        = list(string)
  default     = ["eu-central-1a", "eu-central-1b", "eu-central-1c"]
}

variable "public_subnets" {
  description = "Public subnets (ALBs, NAT)."
  type        = list(string)
  default     = ["10.20.0.0/22", "10.20.4.0/22", "10.20.8.0/22"]
}

variable "database_subnets" {
  description = "Database subnets (production RDS, ElastiCache)."
  type        = list(string)
  default     = ["10.20.16.0/22", "10.20.20.0/22", "10.20.24.0/22"]
}

variable "private_subnets" {
  description = "Private subnets (nodes and pod IPs)."
  type        = list(string)
  default     = ["10.20.32.0/19", "10.20.64.0/19", "10.20.96.0/19"]
}

variable "interface_endpoints" {
  description = "Interface VPC endpoints: image pulls, credentials and secrets keep working privately if NAT egress is impaired."
  type        = list(string)
  default     = ["ecr.api", "ecr.dkr", "sts", "secretsmanager", "eks-auth", "logs"]
}

variable "kubernetes_version" {
  description = "EKS Kubernetes version."
  type        = string
  default     = "1.37"
}

variable "endpoint_public_access" {
  description = "Public API endpoint. Production: keep false (private endpoint only)."
  type        = bool
  default     = false

  validation {
    condition     = var.endpoint_public_access == false
    error_message = "The production API endpoint stays private."
  }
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
      instance_types = ["m7i.xlarge", "m6i.xlarge"]
      min_size       = 3
      max_size       = 9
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
  description = "Roles with read-only access to the production namespace."
  type        = list(string)
  default     = []
}

variable "nonprod_ecr_repository_arns" {
  description = "Non-prod ECR repository ARNs the promotion role may pull from (output ecr_repository_arns of the non-prod foundation)."
  type        = list(string)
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
  description = "Monthly cost budget of the production account."
  type        = number
  default     = 3000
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
