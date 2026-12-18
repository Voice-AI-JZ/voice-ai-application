output "address" {
  description = "Endpoint host name."
  value       = module.db.db_instance_address
}

output "port" {
  description = "Port."
  value       = module.db.db_instance_port
}

output "database_name" {
  description = "Database name."
  value       = var.database_name
}

output "identifier" {
  description = "DB instance identifier."
  value       = module.db.db_instance_identifier
}

output "master_user_secret_arn" {
  description = "Secrets Manager secret holding the RDS-managed master password (db-bootstrap only)."
  value       = module.db.db_instance_master_user_secret_arn
}

output "security_group_id" {
  description = "Security group of the instance."
  value       = aws_security_group.this.id
}
