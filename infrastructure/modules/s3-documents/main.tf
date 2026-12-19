# Document bucket of one environment (terraform-aws-modules/s3-bucket). Private, TLS-only, encrypted, versioned.
# Uploads go through the API (server-side), downloads are browser navigations to 5-minute presigned GET URLs, so no CORS
# rule is needed. A bucket policy denies object access to every principal except the environment's workload roles and
# the listed administrators: read-only AWS roles (e.g. the Terraform plan role) cannot read customer documents.

data "aws_iam_policy_document" "objects" {
  statement {
    sid     = "OnlyWorkloadsTouchDocuments"
    effect  = "Deny"
    actions = ["s3:GetObject", "s3:GetObjectVersion", "s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    resources = ["arn:aws:s3:::${var.bucket_name}/*"]
    condition {
      test     = "ArnNotLike"
      variable = "aws:PrincipalArn"
      values   = concat(var.workload_role_arns, var.admin_role_arns)
    }
  }
}

module "bucket" {
  source  = "terraform-aws-modules/s3-bucket/aws"
  version = "5.18.0"

  bucket        = var.bucket_name
  force_destroy = var.force_destroy

  # The application sends ServerSideEncryption=AES256 on every PutObject; the default matches it.
  server_side_encryption_configuration = {
    rule = {
      apply_server_side_encryption_by_default = { sse_algorithm = "AES256" }
    }
  }
  versioning = { enabled = true }

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true

  control_object_ownership = true
  object_ownership         = "BucketOwnerEnforced"

  attach_deny_insecure_transport_policy = true
  attach_require_latest_tls_policy      = true
  attach_policy                         = true
  policy                                = data.aws_iam_policy_document.objects.json

  lifecycle_rule = [
    {
      id      = "deleted-documents"
      enabled = true
      filter  = {}
      # A deleted document stays recoverable (previous version) for this many days, then is gone for good.
      noncurrent_version_expiration          = { noncurrent_days = var.noncurrent_version_days }
      expiration                             = { expired_object_delete_marker = true }
      abort_incomplete_multipart_upload_days = 3
    }
  ]

  tags = var.tags
}
