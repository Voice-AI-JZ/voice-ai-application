output "vpc_id" {
  description = "VPC id."
  value       = module.vpc.vpc_id
}

output "vpc_cidr" {
  description = "VPC CIDR block."
  value       = module.vpc.vpc_cidr_block
}

output "public_subnet_ids" {
  description = "Public subnet ids (ALBs)."
  value       = module.vpc.public_subnets
}

output "public_subnet_cidrs" {
  description = "Public subnet CIDRs (ALB source addresses for NetworkPolicies)."
  value       = module.vpc.public_subnets_cidr_blocks
}

output "private_subnet_ids" {
  description = "Private subnet ids (EKS nodes and pods)."
  value       = module.vpc.private_subnets
}

output "private_subnet_cidrs" {
  description = "Private subnet CIDRs (nodes, pods, EKS control-plane ENIs)."
  value       = module.vpc.private_subnets_cidr_blocks
}

output "database_subnet_ids" {
  description = "Database subnet ids."
  value       = module.vpc.database_subnets
}

output "database_subnet_cidrs" {
  description = "Database subnet CIDRs (RDS/ElastiCache destinations for NetworkPolicies)."
  value       = module.vpc.database_subnets_cidr_blocks
}

output "database_subnet_group_name" {
  description = "RDS DB subnet group over the database subnets."
  value       = module.vpc.database_subnet_group_name
}

output "nat_public_ips" {
  description = "Elastic IPs of the NAT gateways (egress addresses, e.g. for provider allow-lists)."
  value       = module.vpc.nat_public_ips
}
