# State: s3://<bucket>/nonprod/foundation/terraform.tfstate with native S3 locking (a .tflock object; no DynamoDB).
# bucket and region come from ../backend.hcl:  terraform init -backend-config=../backend.hcl
terraform {
  backend "s3" {
    key          = "nonprod/foundation/terraform.tfstate"
    encrypt      = true
    use_lockfile = true
  }
}
