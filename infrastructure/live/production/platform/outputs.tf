output "external_secrets_controller_role_arn" {
  description = "Input external_secrets_controller_role_arn of the data layers (read from this layer's state)."
  value       = module.platform.external_secrets_controller_role_arn
}

output "platform_secret_names" {
  description = "Secrets to populate (scripts/populate-secrets.sh platform)."
  value       = module.platform.platform_secret_names
}
