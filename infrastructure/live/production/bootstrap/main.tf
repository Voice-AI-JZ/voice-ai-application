# Bootstrap of the production account: state bucket, GitHub OIDC provider, Terraform plan/apply roles.
# First run uses local state (the bucket does not exist yet): infrastructure/scripts/bootstrap-account.sh production
module "bootstrap" {
  source = "../../../modules/bootstrap"

  account_group             = local.account_group
  aws_region                = var.aws_region
  github_owner              = var.github_owner
  infrastructure_repository = var.infrastructure_repository
  allow_pull_request_plans  = var.allow_pull_request_plans
  tags                      = local.tags
}
