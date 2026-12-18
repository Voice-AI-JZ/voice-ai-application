output "helm_values" {
  description = "Values for gitops/<repo>/environments/production/values.yaml (non-secret)."
  value = {
    publicHost                           = var.public_host
    "config.s3Bucket"                    = module.environment.documents_bucket
    "externalSecrets.clusterSecretStore" = "voiceai-production"
    "ingress.certificateArn"             = module.environment.certificate_arn
    "api.forwardedAllowIps"              = local.foundation.vpc_cidr
    "networkPolicy.albSourceCidrs"       = local.foundation.public_subnet_cidrs
    "networkPolicy.probeSourceCidrs"     = local.foundation.private_subnet_cidrs
    "networkPolicy.kubeApiCidrs"         = local.foundation.private_subnet_cidrs
    "networkPolicy.dataCidrs"            = local.foundation.database_subnet_cidrs
  }
}

output "certificate_validation_records" {
  description = "Create these DNS records when no Route 53 zone is managed here."
  value       = module.environment.certificate_validation_records
}

output "secret_names" {
  description = "Secrets to populate with scripts/populate-secrets.sh (production)."
  value       = module.environment.secret_names
}

output "database_master_secret_arn" {
  description = "RDS-managed master secret (scripts/db-bootstrap.sh)."
  value       = module.environment.database_master_secret_arn
}

output "database_endpoint" {
  description = "RDS endpoint."
  value       = module.environment.database_endpoint
}

output "alarm_topic_arn" {
  description = "SNS topic of the environment's alarms."
  value       = module.environment.alarm_topic_arn
}
