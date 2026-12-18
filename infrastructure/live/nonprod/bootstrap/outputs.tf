output "state_bucket" {
  description = "State bucket for ../backend.hcl."
  value       = module.bootstrap.state_bucket
}

output "terraform_plan_role_arn" {
  description = "GitHub environment variable TF_ROLE_ARN of the plan environment."
  value       = module.bootstrap.terraform_plan_role_arn
}

output "terraform_apply_role_arn" {
  description = "GitHub environment variable TF_ROLE_ARN of the apply environment."
  value       = module.bootstrap.terraform_apply_role_arn
}

output "github_oidc_provider_arn" {
  description = "GitHub OIDC provider ARN."
  value       = module.bootstrap.github_oidc_provider_arn
}
