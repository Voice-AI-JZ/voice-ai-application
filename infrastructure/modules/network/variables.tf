variable "name" {
  description = "Name prefix of the VPC and its resources (e.g. voiceai-nonprod)."
  type        = string
}

variable "cidr" {
  description = "VPC IPv4 CIDR block (e.g. 10.10.0.0/16). Must not overlap networks you may peer with later."
  type        = string
}

variable "azs" {
  description = "Availability Zones to use (three recommended; at least two)."
  type        = list(string)

  validation {
    condition     = length(var.azs) >= 2
    error_message = "Use at least two Availability Zones."
  }
}

variable "public_subnets" {
  description = "Public subnet CIDRs, one per AZ (ALBs, NAT gateways)."
  type        = list(string)
}

variable "private_subnets" {
  description = "Private subnet CIDRs, one per AZ (EKS nodes; with the VPC CNI also every pod IP). Size them generously."
  type        = list(string)
}

variable "database_subnets" {
  description = "Database subnet CIDRs, one per AZ (RDS, ElastiCache). No internet route."
  type        = list(string)
}

variable "single_nat_gateway" {
  description = "true = one NAT gateway for the VPC (non-prod cost profile); false = one per AZ (production)."
  type        = bool
}

variable "interface_endpoints" {
  description = "AWS interface endpoint services to create (e.g. ecr.api, ecr.dkr, sts, secretsmanager, eks-auth, logs)."
  type        = list(string)
  default     = []
}

variable "flow_log_retention_days" {
  description = "Retention of rejected-traffic VPC flow logs in CloudWatch; 0 disables flow logs."
  type        = number
  default     = 30
}

variable "tags" {
  description = "Tags for all resources."
  type        = map(string)
  default     = {}
}
