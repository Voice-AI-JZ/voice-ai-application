# RDS PostgreSQL for one environment (terraform-aws-modules/rds). Private only, encrypted, TLS enforced
# (rds.force_ssl), automated backups with point-in-time recovery, master password managed by RDS in Secrets Manager
# (never in Terraform state). The application never uses the master user: infrastructure/scripts/db-bootstrap.sh
# creates the voiceai_migrator (DDL) and voiceai_app (DML) roles and the extensions.

resource "aws_security_group" "this" {
  #checkov:skip=CKV2_AWS_5:Attached to the DB instance through the rds module input vpc_security_group_ids
  name_prefix = "${var.identifier}-pg-"
  description = "${var.identifier}: Postgres from the EKS nodes/pods and the admin host only"
  vpc_id      = var.vpc_id
  tags        = merge(var.tags, { Name = "${var.identifier}-postgres" })

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_vpc_security_group_ingress_rule" "postgres" {
  for_each                     = toset(var.allowed_security_group_ids)
  security_group_id            = aws_security_group.this.id
  description                  = "Postgres from ${each.value}"
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = each.value
}

module "db" {
  source  = "terraform-aws-modules/rds/aws"
  version = "7.2.2"

  identifier = var.identifier

  engine               = "postgres"
  engine_version       = var.engine_version
  family               = var.parameter_group_family
  major_engine_version = var.major_engine_version
  instance_class       = var.instance_class

  allocated_storage     = var.allocated_storage_gb
  max_allocated_storage = var.max_allocated_storage_gb
  storage_type          = "gp3"
  storage_encrypted     = true

  db_name                     = var.database_name
  username                    = var.master_username
  manage_master_user_password = true
  port                        = 5432

  multi_az               = var.multi_az
  create_db_subnet_group = false
  db_subnet_group_name   = var.db_subnet_group_name
  vpc_security_group_ids = [aws_security_group.this.id]
  publicly_accessible    = false
  ca_cert_identifier     = var.ca_cert_identifier

  backup_retention_period  = var.backup_retention_days
  backup_window            = "02:00-03:00"
  maintenance_window       = "Sun:03:30-Sun:04:30"
  copy_tags_to_snapshot    = true
  deletion_protection      = var.deletion_protection
  skip_final_snapshot      = !var.deletion_protection
  delete_automated_backups = !var.deletion_protection
  apply_immediately        = false

  auto_minor_version_upgrade  = true
  allow_major_version_upgrade = false

  performance_insights_enabled          = true
  performance_insights_retention_period = 7
  create_monitoring_role                = true
  monitoring_interval                   = 60
  monitoring_role_name                  = "${var.identifier}-rds-monitoring"

  enabled_cloudwatch_logs_exports        = ["postgresql", "upgrade"]
  create_cloudwatch_log_group            = true
  cloudwatch_log_group_retention_in_days = var.log_retention_days

  parameters = [
    { name = "rds.force_ssl", value = "1" },
    # Slow queries and lock waits land in the postgresql log (CloudWatch).
    { name = "log_min_duration_statement", value = tostring(var.slow_query_ms) },
    { name = "log_lock_waits", value = "1" },
    # A forgotten transaction must not hold locks or connections for ever.
    { name = "idle_in_transaction_session_timeout", value = "300000" },
  ]

  tags = var.tags
}

# ---------- alarms ----------
locals {
  alarms = {
    cpu = {
      metric = "CPUUtilization", stat = "Average", op = "GreaterThanThreshold", threshold = 80,
      text   = "CPU above 80 % for 15 minutes"
    }
    storage = {
      metric = "FreeStorageSpace", stat = "Minimum", op = "LessThanThreshold", threshold = var.free_storage_alarm_bytes,
      text   = "free storage low (autoscaling may be at its maximum)"
    }
    memory = {
      metric = "FreeableMemory", stat = "Minimum", op = "LessThanThreshold", threshold = 134217728,
      text   = "freeable memory below 128 MiB"
    }
    connections = {
      metric = "DatabaseConnections", stat = "Maximum", op = "GreaterThanThreshold", threshold = var.connections_alarm_threshold,
      text   = "connections above the budgeted limit (see the connection budget in docs/aws/operations.md)"
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "this" {
  for_each            = var.alarm_topic_arn == null ? {} : local.alarms
  alarm_name          = "${var.identifier}-rds-${each.key}"
  alarm_description   = "RDS ${var.identifier}: ${each.value.text}"
  namespace           = "AWS/RDS"
  metric_name         = each.value.metric
  statistic           = each.value.stat
  comparison_operator = each.value.op
  threshold           = each.value.threshold
  period              = 300
  evaluation_periods  = 3
  treat_missing_data  = "breaching"
  dimensions          = { DBInstanceIdentifier = module.db.db_instance_identifier }
  alarm_actions       = [var.alarm_topic_arn]
  ok_actions          = [var.alarm_topic_arn]
  tags                = var.tags
}
