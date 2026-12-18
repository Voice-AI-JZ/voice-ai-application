variable "identifier" {
  description = "DB instance identifier (e.g. voiceai-dev)."
  type        = string
}

variable "engine_version" {
  description = "PostgreSQL version. 16 matches the local/CI image (pgvector/pgvector:pg16); RDS 16 ships pgvector and btree_gist."
  type        = string
  default     = "16"
}

variable "parameter_group_family" {
  description = "Parameter group family matching engine_version."
  type        = string
  default     = "postgres16"
}

variable "major_engine_version" {
  description = "Major engine version (option group)."
  type        = string
  default     = "16"
}

variable "instance_class" {
  description = "Instance class (non-prod e.g. db.t4g.small; production e.g. db.m7g.large)."
  type        = string
}

variable "allocated_storage_gb" {
  description = "Initial storage."
  type        = number
  default     = 20
}

variable "max_allocated_storage_gb" {
  description = "Storage autoscaling ceiling."
  type        = number
  default     = 100
}

variable "database_name" {
  description = "Initial database name."
  type        = string
  default     = "voiceai"
}

variable "master_username" {
  description = "Master user (administration only; the application has its own roles)."
  type        = string
  default     = "voiceai_admin"
}

variable "multi_az" {
  description = "Synchronous standby in another AZ with automatic failover (production)."
  type        = bool
}

variable "backup_retention_days" {
  description = "Automated backup retention = point-in-time recovery window."
  type        = number
}

variable "deletion_protection" {
  description = "Deletion protection and a final snapshot (production)."
  type        = bool
}

variable "ca_cert_identifier" {
  description = "Server certificate authority (its root is in the RDS CA bundle baked into the backend image)."
  type        = string
  default     = "rds-ca-rsa2048-g1"
}

variable "vpc_id" {
  description = "VPC id."
  type        = string
}

variable "db_subnet_group_name" {
  description = "DB subnet group over the database subnets."
  type        = string
}

variable "allowed_security_group_ids" {
  description = "Security groups allowed on 5432 (EKS nodes/pods, admin host)."
  type        = list(string)
}

variable "slow_query_ms" {
  description = "log_min_duration_statement in milliseconds."
  type        = number
  default     = 1000
}

variable "log_retention_days" {
  description = "CloudWatch retention of the Postgres logs."
  type        = number
  default     = 30
}

variable "alarm_topic_arn" {
  description = "SNS topic for CloudWatch alarms; null = no alarms."
  type        = string
  default     = null
}

variable "free_storage_alarm_bytes" {
  description = "Alarm when free storage drops below this many bytes."
  type        = number
  default     = 5368709120
}

variable "connections_alarm_threshold" {
  description = "Alarm when connections exceed this (the planned connection budget)."
  type        = number
  default     = 80
}

variable "tags" {
  description = "Tags for all resources."
  type        = map(string)
  default     = {}
}
