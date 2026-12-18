output "state_bucket" {
  description = "Terraform state bucket (put it into live/<account>/backend.hcl)."
  value       = module.state_bucket.s3_bucket_id
}

output "state_kms_key_arn" {
  description = "KMS key encrypting the state bucket."
  value       = aws_kms_key.state.arn
}

output "github_oidc_provider_arn" {
  description = "GitHub Actions OIDC provider."
  value       = module.github_oidc_provider.arn
}

output "terraform_plan_role_arn" {
  description = "Role for terraform plan (GitHub variable TF_PLAN_ROLE_ARN of the account's plan environment)."
  value       = module.plan_role.arn
}

output "terraform_apply_role_arn" {
  description = "Role for terraform apply (GitHub variable TF_APPLY_ROLE_ARN of the account's apply environment)."
  value       = module.apply_role.arn
}
