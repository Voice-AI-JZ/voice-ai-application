output "vpc_id" {
  description = "VPC id."
  value       = module.network.vpc_id
}

output "vpc_cidr" {
  description = "VPC CIDR (api.forwardedAllowIps in the Helm values)."
  value       = module.network.vpc_cidr
}

output "public_subnet_cidrs" {
  description = "networkPolicy.albSourceCidrs in the Helm values."
  value       = module.network.public_subnet_cidrs
}

output "private_subnet_cidrs" {
  description = "networkPolicy.probeSourceCidrs and kubeApiCidrs in the Helm values."
  value       = module.network.private_subnet_cidrs
}

output "database_subnet_ids" {
  description = "Database subnets (data layers)."
  value       = module.network.database_subnet_ids
}

output "database_subnet_cidrs" {
  description = "networkPolicy.dataCidrs in the Helm values."
  value       = module.network.database_subnet_cidrs
}

output "database_subnet_group_name" {
  description = "RDS subnet group (data layers)."
  value       = module.network.database_subnet_group_name
}

output "cluster_name" {
  description = "EKS cluster name."
  value       = module.eks.cluster_name
}

output "cluster_endpoint" {
  description = "Private Kubernetes API endpoint."
  value       = module.eks.cluster_endpoint
}

output "cluster_certificate_authority_data" {
  description = "API server CA."
  value       = module.eks.cluster_certificate_authority_data
}

output "node_security_group_id" {
  description = "Node/pod security group (allowed into RDS and ElastiCache)."
  value       = module.eks.node_security_group_id
}

output "admin_host_instance_id" {
  description = "aws ssm start-session --target <id>."
  value       = module.admin_host.instance_id
}

output "admin_host_security_group_id" {
  description = "Admin host security group (allowed into RDS for db-bootstrap)."
  value       = module.admin_host.security_group_id
}

output "ci_runner_instance_id" {
  description = "Self-hosted runner instance (register with scripts/register-runner.sh)."
  value       = module.ci_runner.instance_id
}

output "ecr_repository_urls" {
  description = "Repository URLs (GitHub variables ECR_BACKEND_REPOSITORY / ECR_FRONTEND_REPOSITORY)."
  value       = module.ecr.repository_urls
}

output "ecr_repository_arns" {
  description = "Repository ARNs (input of the production foundation: nonprod_ecr_repository_arns)."
  value       = module.ecr.repository_arns
}

output "ci_role_arns" {
  description = "GitHub OIDC roles (AWS_IMAGE_BUILD_ROLE_ARN, AWS_VERIFY_ROLE_ARN)."
  value       = module.ci_roles.role_arns
}
