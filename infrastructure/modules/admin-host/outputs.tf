output "instance_id" {
  description = "Instance id (aws ssm start-session --target <id>)."
  value       = aws_instance.this.id
}

output "role_arn" {
  description = "Instance role ARN (admin: gets an EKS access entry)."
  value       = aws_iam_role.this.arn
}

output "security_group_id" {
  description = "Security group of the host (allowed into RDS for db-bootstrap)."
  value       = aws_security_group.this.id
}
