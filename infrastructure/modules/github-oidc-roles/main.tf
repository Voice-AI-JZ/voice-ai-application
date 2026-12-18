# IAM roles assumed by GitHub Actions through OIDC (no long-lived keys). Each role trusts exact subjects only:
# `repo:<owner>/<repo>:environment:<environment>` (or a ref), never wildcards over organisations or repositories.
# The GitHub OIDC provider itself is created by the bootstrap layer.

module "role" {
  source   = "terraform-aws-modules/iam/aws//modules/iam-role"
  version  = "6.12.0"
  for_each = var.roles

  name            = each.key
  use_name_prefix = false
  description     = each.value.description

  enable_github_oidc = true
  oidc_subjects      = each.value.subjects
  oidc_audiences     = ["sts.amazonaws.com"]

  max_session_duration = each.value.max_session_duration
  permissions_boundary = var.permissions_boundary_arn

  create_inline_policy           = true
  source_inline_policy_documents = [each.value.policy_json]

  tags = var.tags
}
