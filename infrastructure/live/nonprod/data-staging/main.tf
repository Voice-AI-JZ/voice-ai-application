# Data infrastructure of the staging environment (namespace "staging" on the nonprod cluster): RDS, ElastiCache, documents
# bucket, Secrets Manager secrets, workload IAM roles with Pod Identity associations, TLS certificate, alarms.

data "terraform_remote_state" "foundation" {
  backend = "s3"
  config = {
    bucket = var.state_bucket
    key    = "nonprod/foundation/terraform.tfstate"
    region = var.aws_region
  }
}

data "terraform_remote_state" "platform" {
  backend = "s3"
  config = {
    bucket = var.state_bucket
    key    = "nonprod/platform/terraform.tfstate"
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
  environment                          = "staging"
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

  # Production-like engine versions and settings at a smaller size; a release must pass here before production.
  db_instance_class        = "db.t4g.medium"
  db_multi_az              = false
  db_backup_retention_days = 7
  redis_node_type          = "cache.t4g.small"
  redis_replicas           = 0
  separate_broker          = false
  deletion_protection      = false

  smoke_account_email   = var.smoke_account_email
  secret_versions       = var.secret_versions
  alarm_emails          = var.alarm_emails
  break_glass_role_arns = var.break_glass_role_arns
  tags                  = local.tags
}
