# allowed_account_ids: running this root with credentials of any other account fails before a single API call.
provider "aws" {
  region              = var.aws_region
  allowed_account_ids = [var.aws_account_id]

  # CI already runs as the account's Terraform role (GitHub OIDC); operators may assume it explicitly.
  dynamic "assume_role" {
    for_each = var.assume_role_arn == null ? [] : [var.assume_role_arn]
    content {
      role_arn     = assume_role.value
      session_name = "terraform-production-platform"
    }
  }

  default_tags {
    tags = local.tags
  }
}

# Helm talks to the private API endpoint: run this layer from the VPC-connected CI runner or the admin host.
# Short-lived tokens are fetched per operation (aws eks get-token), so long applies never use an expired token.
provider "helm" {
  kubernetes = {
    host                   = local.foundation.cluster_endpoint
    cluster_ca_certificate = base64decode(local.foundation.cluster_certificate_authority_data)
    exec = {
      api_version = "client.authentication.k8s.io/v1beta1"
      command     = "aws"
      args        = concat(["eks", "get-token", "--cluster-name", local.foundation.cluster_name, "--region", var.aws_region], var.assume_role_arn == null ? [] : ["--role-arn", var.assume_role_arn])
    }
  }
}
