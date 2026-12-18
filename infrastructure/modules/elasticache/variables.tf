variable "name" {
  description = "Replication group id (e.g. voiceai-dev-redis)."
  type        = string
}

variable "description" {
  description = "Purpose of the replication group."
  type        = string
}

variable "engine_version" {
  description = "Valkey version supported by ElastiCache."
  type        = string
  default     = "8.2"
}

variable "parameter_group_family" {
  description = "Parameter group family matching engine_version."
  type        = string
  default     = "valkey8"
}

variable "node_type" {
  description = "Node type (non-prod e.g. cache.t4g.micro; production e.g. cache.m7g.large)."
  type        = string
}

variable "replicas" {
  description = "Read replicas; > 0 enables Multi-AZ automatic failover (production)."
  type        = number
  default     = 0
}

variable "auth_token" {
  description = "AUTH token (16-128 printable characters, no @ \" /). Ephemeral: never stored in state."
  type        = string
  sensitive   = true
  ephemeral   = true
}

variable "auth_token_version" {
  description = "Increase to set a new auth_token (rotation)."
  type        = number
  default     = 1
}

variable "vpc_id" {
  description = "VPC id."
  type        = string
}

variable "subnet_ids" {
  description = "Database subnets."
  type        = list(string)
}

variable "allowed_security_group_ids" {
  description = "Security groups allowed on 6379 (EKS nodes/pods)."
  type        = list(string)
}

variable "snapshot_retention_days" {
  description = "Daily snapshot retention (0 = none)."
  type        = number
  default     = 1
}

variable "log_retention_days" {
  description = "Slow-log retention in CloudWatch."
  type        = number
  default     = 14
}

variable "alarm_topic_arn" {
  description = "SNS topic for CloudWatch alarms; null = no alarms."
  type        = string
  default     = null
}

variable "connections_alarm_threshold" {
  description = "Alarm above this many client connections."
  type        = number
  default     = 500
}

variable "tags" {
  description = "Tags for all resources."
  type        = map(string)
  default     = {}
}
