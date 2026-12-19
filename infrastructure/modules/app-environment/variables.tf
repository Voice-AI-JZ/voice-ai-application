variable "environment" {
  description = "Environment name = Kubernetes namespace (dev, qa, staging, production)."
  type        = string

  validation {
    condition     = contains(["dev", "qa", "staging", "production"], var.environment)
    error_message = "environment must be dev, qa, staging or production."
  }
}

variable "cluster_name" {
  description = "EKS cluster the environment runs on (Pod Identity associations, ALB lookup)."
  type        = string
}

variable "vpc_id" {
  description = "VPC id."
  type        = string
}

variable "db_subnet_group_name" {
  description = "RDS DB subnet group (database subnets)."
  type        = string
}

variable "database_subnet_ids" {
  description = "Database subnets (ElastiCache)."
  type        = list(string)
}

variable "node_security_group_id" {
  description = "Security group of the EKS nodes; pods use it (allowed into RDS and ElastiCache)."
  type        = string
}

variable "admin_host_security_group_id" {
  description = "Security group of the admin host (allowed into RDS for db-bootstrap); null if none."
  type        = string
  default     = null
}

variable "external_secrets_controller_role_arn" {
  description = "Pod Identity role of the External Secrets Operator controller (platform layer output); it assumes this environment's read role."
  type        = string
}

variable "public_host" {
  description = "Public hostname of the environment (ACM certificate, DNS record)."
  type        = string
}

variable "route53_zone_id" {
  description = "Hosted zone for DNS validation and the alias record; null = create the validation records by hand (outputs)."
  type        = string
  default     = null
}

variable "create_dns_record" {
  description = "Create the A alias to the environment's ALB (set true after the first Argo CD sync created the ALB)."
  type        = bool
  default     = false
}

variable "db_instance_class" {
  description = "RDS instance class."
  type        = string
}

variable "db_allocated_storage_gb" {
  description = "Initial RDS storage."
  type        = number
  default     = 20
}

variable "db_max_allocated_storage_gb" {
  description = "RDS storage autoscaling ceiling."
  type        = number
  default     = 100
}

variable "db_multi_az" {
  description = "RDS Multi-AZ standby."
  type        = bool
}

variable "db_backup_retention_days" {
  description = "RDS backup retention (PITR window)."
  type        = number
}

variable "db_connections_alarm_threshold" {
  description = "Alarm when RDS connections exceed the planned budget."
  type        = number
  default     = 80
}

variable "redis_node_type" {
  description = "ElastiCache node type for application state."
  type        = string
}

variable "redis_replicas" {
  description = "ElastiCache replicas (> 0: Multi-AZ automatic failover)."
  type        = number
  default     = 0
}

variable "separate_broker" {
  description = "Run the Celery broker on its own replication group (production)."
  type        = bool
  default     = false
}

variable "broker_node_type" {
  description = "Node type of the separate broker group."
  type        = string
  default     = "cache.t4g.small"
}

variable "redis_snapshot_retention_days" {
  description = "ElastiCache snapshot retention."
  type        = number
  default     = 1
}

variable "deletion_protection" {
  description = "Deletion protection for RDS, longer secret recovery window (production)."
  type        = bool
}

variable "documents_bucket_name" {
  description = "Override the documents bucket name (default voiceai-<env>-documents-<account id>)."
  type        = string
  default     = null
}

variable "documents_noncurrent_version_days" {
  description = "Recovery window for deleted documents."
  type        = number
  default     = 30
}

variable "break_glass_role_arns" {
  description = "Administrator role ARNs that may access document objects (wildcards allowed)."
  type        = list(string)
  default     = []
}

variable "smoke_account_email" {
  description = "E-mail of the synthetic monitoring account (an address you control; never a customer)."
  type        = string
}

variable "secret_versions" {
  description = "Version counters of the generated secrets: increase one to generate and store a new value (rotation runbook)."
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
  description = "E-mail recipients of the environment's CloudWatch alarms."
  type        = list(string)
  default     = []
}

variable "alb_5xx_alarm_threshold" {
  description = "Target 5xx responses per 5 minutes that raise an alarm."
  type        = number
  default     = 20
}

variable "tags" {
  description = "Tags for all resources."
  type        = map(string)
  default     = {}
}

variable "allow_destroy" {
  description = "Teardown: documents bucket emptied on destroy, secrets deleted without recovery window (so a re-provisioning can reuse the names), shortest KMS deletion window."
  type        = bool
  default     = false
}
