output "external_secrets_controller_role_arn" {
  description = "Pod Identity role of the External Secrets controller (input of every data-<env> layer)."
  value       = aws_iam_role.eso.arn
}

output "platform_secret_names" {
  description = "Secrets Manager names to populate before Argo CD can read the GitOps repository."
  value       = { for k, s in aws_secretsmanager_secret.platform : k => s.name }
}

output "argocd_namespace" {
  description = "Namespace of Argo CD."
  value       = helm_release.argocd.namespace
}
