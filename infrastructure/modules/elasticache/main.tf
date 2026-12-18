# ElastiCache (Valkey, Redis-OSS compatible) replication group for application coordination state or the Celery broker.
# Cluster mode is disabled: the application uses pattern subscriptions, SCAN and multi-key Lua/MULTI, which Redis
# Cluster would break (docs/plan/aws-migration.md §1.3). Keys must never be evicted (locks, routing records, queued
# tasks), hence maxmemory-policy noeviction: a full instance refuses writes (alarmed) instead of silently losing state.
#
# Written with the provider resources rather than terraform-aws-modules/elasticache because that module (1.11.2) has
# no write-only AUTH token: here the token is ephemeral input and never stored in Terraform state.

resource "aws_security_group" "this" {
  name_prefix = "${var.name}-"
  description = "${var.name}: Redis protocol from the EKS nodes/pods only"
  vpc_id      = var.vpc_id
  tags        = merge(var.tags, { Name = var.name })

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_vpc_security_group_ingress_rule" "redis" {
  for_each                     = toset(var.allowed_security_group_ids)
  security_group_id            = aws_security_group.this.id
  description                  = "Redis from ${each.value}"
  ip_protocol                  = "tcp"
  from_port                    = 6379
  to_port                      = 6379
  referenced_security_group_id = each.value
}

resource "aws_elasticache_subnet_group" "this" {
  name       = var.name
  subnet_ids = var.subnet_ids
  tags       = var.tags
}

resource "aws_elasticache_parameter_group" "this" {
  name   = var.name
  family = var.parameter_group_family

  parameter {
    name  = "maxmemory-policy"
    value = "noeviction"
  }

  tags = var.tags
}

resource "aws_cloudwatch_log_group" "slow_log" {
  #checkov:skip=CKV_AWS_158:CloudWatch Logs encrypts at rest; the slow log holds command names and key ids, no secret values
  #checkov:skip=CKV_AWS_338:Operational slow log, 14 days by design (not an audit log)
  name              = "/aws/elasticache/${var.name}/slow-log"
  retention_in_days = var.log_retention_days
  tags              = var.tags
}

resource "aws_elasticache_replication_group" "this" {
  #checkov:skip=CKV2_AWS_50:Multi-AZ automatic failover is enabled whenever replicas > 0 (production); non-prod is one node by design
  #checkov:skip=CKV_AWS_31:AUTH token is set write-only (auth_token_wo), invisible to the static check; TLS is required
  #checkov:skip=CKV_AWS_191:At-rest encryption with the AWS-managed key; a customer-managed key adds cost without a new control here
  replication_group_id = var.name
  description          = var.description

  engine               = "valkey"
  engine_version       = var.engine_version
  node_type            = var.node_type
  port                 = 6379
  parameter_group_name = aws_elasticache_parameter_group.this.name
  subnet_group_name    = aws_elasticache_subnet_group.this.name
  security_group_ids   = [aws_security_group.this.id]

  # One node (non-prod) or a primary plus replicas with Multi-AZ automatic failover (production).
  num_cache_clusters         = var.replicas + 1
  automatic_failover_enabled = var.replicas > 0
  multi_az_enabled           = var.replicas > 0

  at_rest_encryption_enabled = true
  transit_encryption_enabled = true
  transit_encryption_mode    = "required"
  auth_token_wo              = var.auth_token
  auth_token_wo_version      = var.auth_token_version
  # ROTATE keeps the old token valid alongside the new one until pods picked up the new secret (rotation runbook).
  auth_token_update_strategy = "ROTATE"

  snapshot_retention_limit   = var.snapshot_retention_days
  snapshot_window            = "01:00-02:00"
  maintenance_window         = "sun:04:30-sun:05:30"
  auto_minor_version_upgrade = true
  apply_immediately          = false

  log_delivery_configuration {
    destination      = aws_cloudwatch_log_group.slow_log.name
    destination_type = "cloudwatch-logs"
    log_format       = "json"
    log_type         = "slow-log"
  }

  tags = var.tags
}

# ---------- alarms ----------
locals {
  alarms = {
    memory = {
      metric = "DatabaseMemoryUsagePercentage", stat = "Maximum", threshold = 80,
      text   = "memory above 80 % (noeviction: at 100 % writes fail)"
    }
    evictions = {
      metric = "Evictions", stat = "Sum", threshold = 0,
      text   = "keys were evicted (must never happen with noeviction)"
    }
    cpu = {
      metric = "EngineCPUUtilization", stat = "Average", threshold = 80,
      text   = "engine CPU above 80 %"
    }
    connections = {
      metric = "CurrConnections", stat = "Maximum", threshold = var.connections_alarm_threshold,
      text   = "unusually many client connections"
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "this" {
  for_each            = var.alarm_topic_arn == null ? {} : local.alarms
  alarm_name          = "${var.name}-${each.key}"
  alarm_description   = "ElastiCache ${var.name}: ${each.value.text}"
  namespace           = "AWS/ElastiCache"
  metric_name         = each.value.metric
  statistic           = each.value.stat
  comparison_operator = "GreaterThanThreshold"
  threshold           = each.value.threshold
  period              = 300
  evaluation_periods  = 2
  treat_missing_data  = "notBreaching"
  dimensions          = { ReplicationGroupId = aws_elasticache_replication_group.this.id }
  alarm_actions       = [var.alarm_topic_arn]
  ok_actions          = [var.alarm_topic_arn]
  tags                = var.tags
}
