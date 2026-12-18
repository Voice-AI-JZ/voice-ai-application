output "bucket_name" {
  description = "Bucket name (S3_BUCKET_NAME of the environment)."
  value       = module.bucket.s3_bucket_id
}

output "bucket_arn" {
  description = "Bucket ARN."
  value       = module.bucket.s3_bucket_arn
}
