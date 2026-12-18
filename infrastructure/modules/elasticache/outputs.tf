output "primary_endpoint" {
  description = "Primary endpoint host (follows failover)."
  value       = aws_elasticache_replication_group.this.primary_endpoint_address
}

output "port" {
  description = "Port."
  value       = aws_elasticache_replication_group.this.port
}

output "security_group_id" {
  description = "Security group of the replication group."
  value       = aws_security_group.this.id
}
