# Private ECR repositories of one account. Tags are immutable (a commit SHA tag can never point at other content),
# images are scanned on push, and old images expire by count only, so the release that is deployed (always among the
# most recent `keep_tagged_images` releases) is never expired. Non-prod can grant pull access to the production
# promotion role (cross-account copy by digest); nothing else outside the account can read.

locals {
  lifecycle_policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "Untagged layers/manifests left by retried pushes"
        selection = {
          tagStatus   = "untagged"
          countType   = "sinceImagePushed"
          countUnit   = "days"
          countNumber = var.untagged_expiry_days
        }
        action = { type = "expire" }
      },
      {
        rulePriority = 2
        description  = "Keep the most recent releases (rollback window)"
        selection = {
          tagStatus      = "tagged"
          tagPatternList = ["*"]
          countType      = "imageCountMoreThan"
          countNumber    = var.keep_tagged_images
        }
        action = { type = "expire" }
      },
    ]
  })
}

module "repository" {
  source   = "terraform-aws-modules/ecr/aws"
  version  = "3.2.1"
  for_each = toset(var.repositories)

  repository_name                 = each.value
  repository_image_tag_mutability = "IMMUTABLE"
  repository_image_scan_on_push   = true
  repository_encryption_type      = "KMS"
  repository_force_delete         = var.force_delete

  create_lifecycle_policy     = true
  repository_lifecycle_policy = local.lifecycle_policy

  # Cross-account readers (production image promotion); empty = no repository policy beyond the account's IAM.
  attach_repository_policy    = length(var.cross_account_reader_arns) > 0
  create_repository_policy    = length(var.cross_account_reader_arns) > 0
  repository_read_access_arns = var.cross_account_reader_arns

  tags = var.tags
}
