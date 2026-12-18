# Per-account bootstrap, applied once by an administrator (local state first, then migrated into the bucket it
# creates; see infrastructure/README.md "Bootstrap"):
#   - S3 bucket for every Terraform state of this account: versioned, KMS-encrypted, public access blocked, TLS only,
#     native S3 locking (use_lockfile) — no DynamoDB table
#   - the GitHub Actions OIDC identity provider
#   - the Terraform plan and apply roles that GitHub Actions assumes for the infrastructure repository

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  partition   = data.aws_partition.current.partition
  account_id  = data.aws_caller_identity.current.account_id
  bucket_name = coalesce(var.state_bucket_name, "voiceai-${var.account_group}-tfstate-${local.account_id}")
  infra_repo  = "${var.github_owner}/${var.infrastructure_repository}"
  plan_role   = "voiceai-${var.account_group}-terraform-plan"
  apply_role  = "voiceai-${var.account_group}-terraform-apply"
  plan_subjects = concat(
    ["repo:${local.infra_repo}:environment:${var.account_group}-plan"],
    var.allow_pull_request_plans ? ["repo:${local.infra_repo}:pull_request"] : []
  )
}


data "aws_iam_policy_document" "state_key" {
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

resource "aws_kms_key" "state" {
  description             = "Terraform state of the voiceai ${var.account_group} account"
  policy                  = data.aws_iam_policy_document.state_key.json
  enable_key_rotation     = true
  deletion_window_in_days = 30
  tags                    = var.tags
}

resource "aws_kms_alias" "state" {
  name          = "alias/voiceai-${var.account_group}-tfstate"
  target_key_id = aws_kms_key.state.key_id
}

module "state_bucket" {
  source  = "terraform-aws-modules/s3-bucket/aws"
  version = "5.18.0"

  bucket        = local.bucket_name
  force_destroy = false

  versioning = { enabled = true }
  server_side_encryption_configuration = {
    rule = {
      apply_server_side_encryption_by_default = {
        sse_algorithm     = "aws:kms"
        kms_master_key_id = aws_kms_key.state.arn
      }
      bucket_key_enabled = true
    }
  }

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true

  control_object_ownership = true
  object_ownership         = "BucketOwnerEnforced"

  attach_deny_insecure_transport_policy = true
  attach_require_latest_tls_policy      = true

  # Old state versions are the recovery path (restore a previous version after a bad apply); keep 90 days of them.
  lifecycle_rule = [
    {
      id      = "state-history"
      enabled = true
      filter  = {}
      noncurrent_version_expiration = {
        noncurrent_days           = 90
        newer_noncurrent_versions = 20
      }
      abort_incomplete_multipart_upload_days = 7
    }
  ]

  tags = var.tags
}

module "github_oidc_provider" {
  source  = "terraform-aws-modules/iam/aws//modules/iam-oidc-provider"
  version = "6.12.0"

  url  = "https://token.actions.githubusercontent.com"
  tags = var.tags
}

# ---------- state access shared by both roles ----------
data "aws_iam_policy_document" "state_access" {
  statement {
    sid       = "StateBucketList"
    actions   = ["s3:ListBucket", "s3:GetBucketVersioning", "s3:GetBucketLocation"]
    resources = [module.state_bucket.s3_bucket_arn]
  }
  statement {
    sid       = "StateRead"
    actions   = ["s3:GetObject"]
    resources = ["${module.state_bucket.s3_bucket_arn}/*"]
  }
  statement {
    sid       = "LockFiles"
    actions   = ["s3:PutObject", "s3:DeleteObject"]
    resources = ["${module.state_bucket.s3_bucket_arn}/*.tflock"]
  }
  statement {
    sid       = "StateKey"
    actions   = ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey", "kms:DescribeKey"]
    resources = [aws_kms_key.state.arn]
  }
}

data "aws_iam_policy_document" "state_write" {
  statement {
    sid       = "StateWrite"
    actions   = ["s3:PutObject"]
    resources = ["${module.state_bucket.s3_bucket_arn}/*.tfstate"]
  }
}

# Plan role: read-only AWS view. It may not read object data outside the state bucket (customer documents) and may
# read secret values only where Terraform refreshes its own generated secrets.
data "aws_iam_policy_document" "plan_guardrails" {
  statement {
    sid           = "NoForeignObjectData"
    effect        = "Deny"
    actions       = ["s3:GetObject", "s3:GetObjectVersion"]
    not_resources = ["${module.state_bucket.s3_bucket_arn}/*"]
  }
  statement {
    sid       = "RefreshGeneratedSecrets"
    actions   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
    resources = ["arn:${local.partition}:secretsmanager:*:${local.account_id}:secret:voiceai/*"]
  }
  statement {
    sid       = "DecryptGeneratedSecrets"
    actions   = ["kms:Decrypt"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["secretsmanager.${var.aws_region}.amazonaws.com"]
    }
  }
}

# Apply role: broad by necessity (it creates VPCs, clusters, IAM roles), but it cannot weaken the foundations it runs on.
data "aws_iam_policy_document" "apply_guardrails" {
  statement {
    sid    = "ProtectBootstrapIdentity"
    effect = "Deny"
    actions = [
      "iam:UpdateAssumeRolePolicy", "iam:DeleteRole", "iam:PutRolePolicy", "iam:DeleteRolePolicy",
      "iam:AttachRolePolicy", "iam:DetachRolePolicy", "iam:PutRolePermissionsBoundary", "iam:DeleteRolePermissionsBoundary",
    ]
    resources = [
      "arn:${local.partition}:iam::${local.account_id}:role/${local.plan_role}",
      "arn:${local.partition}:iam::${local.account_id}:role/${local.apply_role}",
    ]
  }
  statement {
    sid       = "ProtectOidcProvider"
    effect    = "Deny"
    actions   = ["iam:DeleteOpenIDConnectProvider", "iam:UpdateOpenIDConnectProviderThumbprint", "iam:AddClientIDToOpenIDConnectProvider", "iam:RemoveClientIDFromOpenIDConnectProvider"]
    resources = [module.github_oidc_provider.arn]
  }
  statement {
    sid    = "ProtectStateBucket"
    effect = "Deny"
    actions = [
      "s3:DeleteBucket", "s3:PutBucketPolicy", "s3:DeleteBucketPolicy", "s3:PutBucketVersioning",
      "s3:PutLifecycleConfiguration", "s3:PutEncryptionConfiguration", "s3:PutBucketPublicAccessBlock",
      "s3:DeleteObjectVersion",
    ]
    resources = [module.state_bucket.s3_bucket_arn, "${module.state_bucket.s3_bucket_arn}/*"]
  }
  statement {
    sid       = "ProtectStateKey"
    effect    = "Deny"
    actions   = ["kms:ScheduleKeyDeletion", "kms:DisableKey", "kms:PutKeyPolicy", "kms:DisableKeyRotation"]
    resources = [aws_kms_key.state.arn]
  }
}

module "plan_role" {
  source  = "terraform-aws-modules/iam/aws//modules/iam-role"
  version = "6.12.0"

  name                 = local.plan_role
  use_name_prefix      = false
  description          = "GitHub Actions: terraform plan for the ${var.account_group} account (read-only)"
  enable_github_oidc   = true
  oidc_subjects        = local.plan_subjects
  oidc_audiences       = ["sts.amazonaws.com"]
  max_session_duration = 3600

  policies = {
    ReadOnlyAccess = "arn:${local.partition}:iam::aws:policy/ReadOnlyAccess"
  }
  create_inline_policy           = true
  source_inline_policy_documents = [data.aws_iam_policy_document.state_access.json, data.aws_iam_policy_document.plan_guardrails.json]

  tags = var.tags
}

module "apply_role" {
  source  = "terraform-aws-modules/iam/aws//modules/iam-role"
  version = "6.12.0"

  name                 = local.apply_role
  use_name_prefix      = false
  description          = "GitHub Actions: terraform apply for the ${var.account_group} account (protected environment only)"
  enable_github_oidc   = true
  oidc_subjects        = ["repo:${local.infra_repo}:environment:${var.account_group}-apply"]
  oidc_audiences       = ["sts.amazonaws.com"]
  max_session_duration = 7200

  policies = {
    AdministratorAccess = "arn:${local.partition}:iam::aws:policy/AdministratorAccess"
  }
  create_inline_policy = true
  source_inline_policy_documents = [
    data.aws_iam_policy_document.state_access.json,
    data.aws_iam_policy_document.state_write.json,
    data.aws_iam_policy_document.apply_guardrails.json,
  ]

  tags = var.tags
}
