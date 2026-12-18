output "role_arns" {
  description = "Role ARNs by name (set them as GitHub variables, e.g. AWS_BUILD_ROLE_ARN)."
  value       = { for name, role in module.role : name => role.arn }
}
