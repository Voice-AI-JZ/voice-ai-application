# Data infrastructure of the production environment (namespace "production" on the production cluster): RDS, ElastiCache, documents
# bucket, Secrets Manager secrets, workload IAM roles with Pod Identity associations, TLS certificate, alarms.

data "terraform_remote_state" "foundation" {
  backend = "s3"
  config = {
    bucket = var.state_bucket
    key    = "production/foundation/terraform.tfstate"
    region = var.aws_region
  }
}

data "terraform_remote_state" "platform" {
  backend = "s3"
  config = {
    bucket = var.state_bucket
    key    = "production/platform/terraform.tfstate"
    region = var.aws_region
  }
}

locals {
  foundation = data.terraform_remote_state.foundation.outputs
  platform   = data.terraform_remote_state.platform.outputs
}

module "environment" {
  source = "../../../modules/app-environment"

  allow_destroy                        = var.allow_destroy
  environment                          = "production"
  cluster_name                         = local.foundation.cluster_name
  vpc_id                               = local.foundation.vpc_id
  db_subnet_group_name                 = local.foundation.database_subnet_group_name
  database_subnet_ids                  = local.foundation.database_subnet_ids
  node_security_group_id               = local.foundation.node_security_group_id
  admin_host_security_group_id         = local.foundation.admin_host_security_group_id
  external_secrets_controller_role_arn = local.platform.external_secrets_controller_role_arn

  public_host       = var.public_host
  route53_zone_id   = var.route53_zone_id
  create_dns_record = var.create_dns_record

  # High-availability profile: Multi-AZ RDS, Redis primary + replica with automatic failover, a separate broker
  # replication group, 30 days of point-in-time recovery, deletion protection.
  db_instance_class              = "db.m7g.large"
  db_allocated_storage_gb        = 50
  db_max_allocated_storage_gb    = 500
  db_multi_az                    = true
  db_backup_retention_days       = 30
  db_connections_alarm_threshold = 300
  redis_node_type                = "cache.m7g.large"
  redis_replicas                 = 1
  separate_broker                = true
  broker_node_type               = "cache.m7g.large"
  redis_snapshot_retention_days  = 7
  deletion_protection            = !var.allow_destroy # teardown: no final snapshot either (take one by hand if you need it)

  smoke_account_email   = var.smoke_account_email
  secret_versions       = var.secret_versions
  alarm_emails          = var.alarm_emails
  break_glass_role_arns = var.break_glass_role_arns
  tags                  = local.tags
}
