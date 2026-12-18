# State: s3://<bucket>/production/bootstrap/terraform.tfstate with native S3 locking (a .tflock object; no DynamoDB).
# bucket and region come from ../backend.hcl:  terraform init -backend-config=../backend.hcl
terraform {
  backend "s3" {
    key          = "production/bootstrap/terraform.tfstate"
    encrypt      = true
    use_lockfile = true
  }
}
