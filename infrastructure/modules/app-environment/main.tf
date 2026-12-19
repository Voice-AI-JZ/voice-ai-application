# Everything one application environment (dev, qa, staging or production) owns in AWS, isolated from the others:
# its own RDS instance, ElastiCache replication group(s), document bucket, Secrets Manager secrets (own KMS key),
# workload IAM roles bound to its namespace through EKS Pod Identity, the IAM role its ClusterSecretStore assumes,
# its TLS certificate and alarms. Nothing here talks to the Kubernetes API.

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  env        = var.environment
  name       = "voiceai-${var.environment}"
  account_id = data.aws_caller_identity.current.account_id
  secret_ns  = "voiceai/${var.environment}"
  tags       = merge(var.tags, { Environment = var.environment })

  bucket_name = coalesce(var.documents_bucket_name, "${local.name}-documents-${local.account_id}")
  s3_prefix   = "documents/"

  # Pod Identity roles of the application workloads: Kubernetes ServiceAccount => S3 actions on the documents prefix.
  workloads = {
    api        = ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"] # upload, presigned download, delete on failed DB write
    ingestion  = ["s3:GetObject"]                                    # read the uploaded file
    dispatcher = ["s3:DeleteObject"]                                 # purge files of deleted documents
  }
}

# ---------- KMS key for this environment's secrets ----------

data "aws_iam_policy_document" "secrets_key" {
  #checkov:skip=CKV_AWS_109:Key policy: "*" is this key only; root delegation to IAM is the AWS default key policy
  #checkov:skip=CKV_AWS_111:Key policy: "*" is this key only; who may use it is decided by IAM policies
  #checkov:skip=CKV_AWS_356:Key policy: "*" is this key only
  # The account's IAM policies decide who may use the key (the AWS default key policy, stated explicitly).
  statement {
    sid       = "AccountIamControl"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:root"]
    }
  }
}

resource "aws_kms_key" "secrets" {
  description             = "Secrets Manager secrets of ${local.name}"
  policy                  = data.aws_iam_policy_document.secrets_key.json
  enable_key_rotation     = true
  deletion_window_in_days = var.allow_destroy ? 7 : 30
  tags                    = local.tags
}

resource "aws_kms_alias" "secrets" {
  name          = "alias/${local.name}-secrets"
  target_key_id = aws_kms_key.secrets.key_id
}

# ---------- alarms topic ----------
resource "aws_sns_topic" "alarms" {
  name              = "${local.name}-alarms"
  kms_master_key_id = "alias/aws/sns"
  tags              = local.tags
}

resource "aws_sns_topic_subscription" "alarms" {
  for_each  = toset(var.alarm_emails)
  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = each.value
}

# ---------- generated credentials: ephemeral, written write-only (never in Terraform state) ----------
# URL-safe characters only, because the External Secrets templates build connection URLs from them.
ephemeral "random_password" "db_app" {
  length  = 40
  special = false
}

ephemeral "random_password" "db_migrator" {
  length  = 40
  special = false
}

ephemeral "random_password" "redis" {
  length  = 64
  special = false
}

ephemeral "random_password" "jwt" {
  length  = 64
  special = false
}

ephemeral "random_password" "internal_token" {
  length  = 48
  special = false
}

ephemeral "random_password" "smoke" {
  length           = 32
  special          = true
  override_special = "-_"
  min_special      = 1
  min_numeric      = 2
  min_lower        = 2
  min_upper        = 2
}

# ---------- data stores ----------
module "postgres" {
  source = "../rds-postgres"

  identifier                  = local.name
  instance_class              = var.db_instance_class
  allocated_storage_gb        = var.db_allocated_storage_gb
  max_allocated_storage_gb    = var.db_max_allocated_storage_gb
  multi_az                    = var.db_multi_az
  backup_retention_days       = var.db_backup_retention_days
  deletion_protection         = var.deletion_protection
  vpc_id                      = var.vpc_id
  db_subnet_group_name        = var.db_subnet_group_name
  allowed_security_group_ids  = compact([var.node_security_group_id, var.admin_host_security_group_id])
  connections_alarm_threshold = var.db_connections_alarm_threshold
  alarm_topic_arn             = aws_sns_topic.alarms.arn
  tags                        = local.tags
}

module "redis" {
  source = "../elasticache"

  name                       = "${local.name}-redis"
  description                = "${local.name}: presence, call routing, locks, rate limits, pub/sub${var.separate_broker ? "" : " and the Celery broker"}"
  node_type                  = var.redis_node_type
  replicas                   = var.redis_replicas
  auth_token                 = ephemeral.random_password.redis.result
  auth_token_version         = var.secret_versions.redis
  vpc_id                     = var.vpc_id
  subnet_ids                 = var.database_subnet_ids
  allowed_security_group_ids = [var.node_security_group_id]
  snapshot_retention_days    = var.redis_snapshot_retention_days
  alarm_topic_arn            = aws_sns_topic.alarms.arn
  tags                       = local.tags
}

# Production: Celery's queues on their own replication group, so a queue backlog can never exhaust the memory that
# presence, routing records and locks need (both share one AUTH token secret).
module "broker" {
  source = "../elasticache"
  count  = var.separate_broker ? 1 : 0

  name                       = "${local.name}-broker"
  description                = "${local.name}: Celery broker (ingestion queue)"
  node_type                  = var.broker_node_type
  replicas                   = var.redis_replicas
  auth_token                 = ephemeral.random_password.redis.result
  auth_token_version         = var.secret_versions.redis
  vpc_id                     = var.vpc_id
  subnet_ids                 = var.database_subnet_ids
  allowed_security_group_ids = [var.node_security_group_id]
  snapshot_retention_days    = var.redis_snapshot_retention_days
  alarm_topic_arn            = aws_sns_topic.alarms.arn
  tags                       = local.tags
}

# ---------- workload roles (EKS Pod Identity) ----------
data "aws_iam_policy_document" "pod_identity_trust" {
  for_each = local.workloads
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]
    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }
    # Session tags set by EKS Pod Identity: only this cluster, namespace and ServiceAccount can use the role.
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/eks-cluster-name"
      values   = [var.cluster_name]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-namespace"
      values   = [var.environment]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-service-account"
      values   = ["voiceai-${each.key}"]
    }
  }
}

resource "aws_iam_role" "workload" {
  for_each           = local.workloads
  name               = "${local.name}-${each.key}"
  description        = "${local.name} ${each.key} pods (ServiceAccount voiceai-${each.key} in namespace ${local.env})"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust[each.key].json
  tags               = local.tags
}

data "aws_iam_policy_document" "workload" {
  for_each = local.workloads
  statement {
    sid       = "DocumentObjects"
    actions   = each.value
    resources = ["${module.documents.bucket_arn}/${local.s3_prefix}*"]
  }
}

resource "aws_iam_role_policy" "workload" {
  for_each = local.workloads
  name     = "documents"
  role     = aws_iam_role.workload[each.key].id
  policy   = data.aws_iam_policy_document.workload[each.key].json
}

resource "aws_eks_pod_identity_association" "workload" {
  for_each        = local.workloads
  cluster_name    = var.cluster_name
  namespace       = var.environment
  service_account = "voiceai-${each.key}"
  role_arn        = aws_iam_role.workload[each.key].arn
  tags            = local.tags
}

module "documents" {
  source = "../s3-documents"

  bucket_name             = local.bucket_name
  workload_role_arns      = [for role in aws_iam_role.workload : role.arn]
  admin_role_arns         = var.break_glass_role_arns
  noncurrent_version_days = var.documents_noncurrent_version_days
  force_destroy           = var.allow_destroy
  tags                    = local.tags
}

# ---------- secrets ----------
locals {
  # Secrets whose values come from outside (provider dashboards): containers only, filled by scripts/populate-secrets.sh.
  external_secrets = {
    livekit       = "LiveKit project API key and secret: {LIVEKIT_API_KEY, LIVEKIT_API_SECRET}"
    providers     = "AI provider keys: {OPENAI_API_KEY, DEEPGRAM_API_KEY, ELEVEN_API_KEY}"
    grafana-cloud = "Grafana Cloud OTLP write credentials for Alloy: {GRAFANA_CLOUD_OTLP_ENDPOINT, GRAFANA_CLOUD_INSTANCE_ID, GRAFANA_CLOUD_API_TOKEN}"
  }
  generated_secrets = {
    app               = "Generated application secrets: {JWT_SECRET, INTERNAL_API_TOKEN}"
    database-app      = "Restricted DML role used by api/ingestion/dispatcher: {username, password}"
    database-migrator = "DDL role used only by the migration Job: {username, password}"
    redis             = "ElastiCache AUTH token: {auth_token}"
    smoke             = "Synthetic monitoring account (not a customer): {SMOKE_ACCOUNT_EMAIL, SMOKE_ACCOUNT_PASSWORD}"
  }
}

resource "aws_secretsmanager_secret" "this" {
  #checkov:skip=CKV2_AWS_57:Generated secrets rotate by increasing secret_versions (coordinated with db-bootstrap and pod restarts); provider keys rotate at the provider; endpoints are not secret
  for_each                = merge(local.external_secrets, local.generated_secrets, { endpoints = "Non-secret connection endpoints (db_host, db_port, db_name, redis_host, redis_port, redis_broker_host, redis_broker_port)" })
  name                    = "${local.secret_ns}/${each.key}"
  description             = each.value
  kms_key_id              = aws_kms_key.secrets.arn
  recovery_window_in_days = var.allow_destroy ? 0 : (var.deletion_protection ? 30 : 7)
  tags                    = local.tags
}

resource "aws_secretsmanager_secret_version" "app" {
  secret_id = aws_secretsmanager_secret.this["app"].id
  secret_string_wo = jsonencode({
    JWT_SECRET         = ephemeral.random_password.jwt.result
    INTERNAL_API_TOKEN = ephemeral.random_password.internal_token.result
  })
  secret_string_wo_version = var.secret_versions.app
}

resource "aws_secretsmanager_secret_version" "database_app" {
  secret_id                = aws_secretsmanager_secret.this["database-app"].id
  secret_string_wo         = jsonencode({ username = "voiceai_app", password = ephemeral.random_password.db_app.result })
  secret_string_wo_version = var.secret_versions.database_app
}

resource "aws_secretsmanager_secret_version" "database_migrator" {
  secret_id                = aws_secretsmanager_secret.this["database-migrator"].id
  secret_string_wo         = jsonencode({ username = "voiceai_migrator", password = ephemeral.random_password.db_migrator.result })
  secret_string_wo_version = var.secret_versions.database_migrator
}

resource "aws_secretsmanager_secret_version" "redis" {
  secret_id                = aws_secretsmanager_secret.this["redis"].id
  secret_string_wo         = jsonencode({ auth_token = ephemeral.random_password.redis.result })
  secret_string_wo_version = var.secret_versions.redis
}

resource "aws_secretsmanager_secret_version" "smoke" {
  secret_id = aws_secretsmanager_secret.this["smoke"].id
  secret_string_wo = jsonencode({
    SMOKE_ACCOUNT_EMAIL    = var.smoke_account_email
    SMOKE_ACCOUNT_PASSWORD = ephemeral.random_password.smoke.result
  })
  secret_string_wo_version = var.secret_versions.smoke
}

# Endpoints are not secret: stored normally, so a changed endpoint (replacement, failover target) updates itself.
resource "aws_secretsmanager_secret_version" "endpoints" {
  secret_id = aws_secretsmanager_secret.this["endpoints"].id
  secret_string = jsonencode({
    db_host           = module.postgres.address
    db_port           = tostring(module.postgres.port)
    db_name           = module.postgres.database_name
    redis_host        = module.redis.primary_endpoint
    redis_port        = tostring(module.redis.port)
    redis_broker_host = var.separate_broker ? module.broker[0].primary_endpoint : module.redis.primary_endpoint
    redis_broker_port = tostring(var.separate_broker ? module.broker[0].port : module.redis.port)
  })
}

# ---------- the role this environment's ClusterSecretStore assumes (via the ESO controller) ----------
data "aws_iam_policy_document" "eso_trust" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]
    principals {
      type        = "AWS"
      identifiers = [var.external_secrets_controller_role_arn]
    }
  }
}

resource "aws_iam_role" "external_secrets" {
  name               = "${local.name}-external-secrets"
  description        = "Read-only access to ${local.secret_ns}/* for the ${local.name} ClusterSecretStore"
  assume_role_policy = data.aws_iam_policy_document.eso_trust.json
  tags               = local.tags
}

data "aws_iam_policy_document" "eso" {
  statement {
    sid       = "ReadEnvironmentSecrets"
    actions   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
    resources = [for s in aws_secretsmanager_secret.this : s.arn]
  }
  statement {
    sid       = "DecryptEnvironmentSecrets"
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.secrets.arn]
  }
}

resource "aws_iam_role_policy" "external_secrets" {
  name   = "read-secrets"
  role   = aws_iam_role.external_secrets.id
  policy = data.aws_iam_policy_document.eso.json
}

# ---------- TLS certificate and (optional) DNS ----------
resource "aws_acm_certificate" "public" {
  domain_name       = var.public_host
  validation_method = "DNS"
  tags              = local.tags

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_route53_record" "validation" {
  for_each = var.route53_zone_id == null ? {} : {
    for o in aws_acm_certificate.public.domain_validation_options : o.domain_name => o
  }
  zone_id         = var.route53_zone_id
  name            = each.value.resource_record_name
  type            = each.value.resource_record_type
  records         = [each.value.resource_record_value]
  ttl             = 300
  allow_overwrite = true
}

resource "aws_acm_certificate_validation" "public" {
  count                   = var.route53_zone_id == null ? 0 : 1
  certificate_arn         = aws_acm_certificate.public.arn
  validation_record_fqdns = [for r in aws_route53_record.validation : r.fqdn]
}

# The ALB is created by the AWS Load Balancer Controller on the first Argo CD sync. Apply again with
# create_dns_record = true afterwards: the record points at the ALB found by the controller's tags.
data "aws_lb" "public" {
  count = var.create_dns_record ? 1 : 0
  tags = {
    "elbv2.k8s.aws/cluster" = var.cluster_name
    "ingress.k8s.aws/stack" = local.name
  }
}

resource "aws_route53_record" "public" {
  count   = var.create_dns_record && var.route53_zone_id != null ? 1 : 0
  zone_id = var.route53_zone_id
  name    = var.public_host
  type    = "A"
  alias {
    name                   = data.aws_lb.public[0].dns_name
    zone_id                = data.aws_lb.public[0].zone_id
    evaluate_target_health = true
  }
}

# ALB alarms (target health, 5xx) once the ALB exists.
resource "aws_cloudwatch_metric_alarm" "alb_5xx" {
  count               = var.create_dns_record ? 1 : 0
  alarm_name          = "${local.name}-alb-target-5xx"
  alarm_description   = "${local.name}: more than ${var.alb_5xx_alarm_threshold} 5xx responses from targets in 5 minutes"
  namespace           = "AWS/ApplicationELB"
  metric_name         = "HTTPCode_Target_5XX_Count"
  statistic           = "Sum"
  comparison_operator = "GreaterThanThreshold"
  threshold           = var.alb_5xx_alarm_threshold
  period              = 300
  evaluation_periods  = 1
  treat_missing_data  = "notBreaching"
  dimensions          = { LoadBalancer = data.aws_lb.public[0].arn_suffix }
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]
  tags                = local.tags
}
