# allowed_account_ids: running this root with credentials of any other account fails before a single API call.
provider "aws" {
  region              = var.aws_region
  allowed_account_ids = [var.aws_account_id]

  # CI already runs as the account's Terraform role (GitHub OIDC); operators may assume it explicitly.
  dynamic "assume_role" {
    for_each = var.assume_role_arn == null ? [] : [var.assume_role_arn]
    content {
      role_arn     = assume_role.value
      session_name = "terraform-production-data-production"
    }
  }

  default_tags {
    tags = local.tags
  }
}
