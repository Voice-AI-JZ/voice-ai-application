output "cluster_name" {
  description = "EKS cluster name."
  value       = module.eks.cluster_name
}

output "cluster_arn" {
  description = "EKS cluster ARN (Argo CD destination name, kubeconfig context)."
  value       = module.eks.cluster_arn
}

output "cluster_endpoint" {
  description = "Kubernetes API endpoint (private unless public access was enabled)."
  value       = module.eks.cluster_endpoint
}

output "cluster_certificate_authority_data" {
  description = "Base64 CA bundle of the API server."
  value       = module.eks.cluster_certificate_authority_data
}

output "cluster_version" {
  description = "Kubernetes version of the control plane."
  value       = module.eks.cluster_version
}

output "node_security_group_id" {
  description = "Security group of the nodes; pods use it too (RDS/ElastiCache allow it)."
  value       = module.eks.node_security_group_id
}

output "cluster_primary_security_group_id" {
  description = "EKS-created cluster security group (attached to managed node ENIs as well)."
  value       = module.eks.cluster_primary_security_group_id
}

output "node_iam_role_arn" {
  description = "IAM role of the managed nodes."
  value       = module.eks.node_iam_role_arn
}

output "node_group_autoscaling_group_names" {
  description = "Auto Scaling groups behind the managed node groups (Cluster Autoscaler auto-discovers them by tag)."
  value       = module.eks.eks_managed_node_groups_autoscaling_group_names
}
