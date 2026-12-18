output "documents_bucket" {
  description = "config.s3Bucket of the environment's Helm values."
  value       = module.documents.bucket_name
}

output "certificate_arn" {
  description = "ingress.certificateArn of the environment's Helm values (valid once DNS validation completed)."
  value       = aws_acm_certificate.public.arn
}

output "certificate_validation_records" {
  description = "DNS records to create by hand when no Route 53 zone is managed here."
  value = [for o in aws_acm_certificate.public.domain_validation_options : {
    name  = o.resource_record_name
    type  = o.resource_record_type
    value = o.resource_record_value
  }]
}

output "external_secrets_role_arn" {
  description = "Role the environment's ClusterSecretStore assumes (platform layer: environments[*].secrets_role_arn)."
  value       = aws_iam_role.external_secrets.arn
}

output "secret_names" {
  description = "Secrets Manager secret names of the environment."
  value       = { for k, s in aws_secretsmanager_secret.this : k => s.name }
}

output "database_master_secret_arn" {
  description = "RDS-managed master secret (only scripts/db-bootstrap.sh uses it)."
  value       = module.postgres.master_user_secret_arn
}

output "database_endpoint" {
  description = "RDS endpoint host and port."
  value       = "${module.postgres.address}:${module.postgres.port}"
}

output "redis_endpoint" {
  description = "ElastiCache primary endpoint."
  value       = module.redis.primary_endpoint
}

output "workload_role_arns" {
  description = "Pod Identity roles by ServiceAccount (voiceai-<name>)."
  value       = { for k, r in aws_iam_role.workload : k => r.arn }
}

output "alarm_topic_arn" {
  description = "SNS topic of the environment's alarms."
  value       = aws_sns_topic.alarms.arn
}
