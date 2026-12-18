output "repository_urls" {
  description = "Repository URLs by name."
  value       = { for name, repo in module.repository : name => repo.repository_url }
}

output "repository_arns" {
  description = "Repository ARNs by name (scope IAM policies to these)."
  value       = { for name, repo in module.repository : name => repo.repository_arn }
}
