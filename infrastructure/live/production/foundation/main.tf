# Production foundation (separate AWS account): its own VPC (NAT gateway per AZ, interface endpoints), EKS cluster,
# ECR repositories that only receive promoted images (copied by digest from non-prod, never rebuilt), operator/runner
# hosts, the production promotion and verification roles, and the cost budget. Nothing in the non-prod account can
# write here.

data "aws_partition" "current" {}

locals {
  name                 = "voiceai-production"
  role_prefix          = "arn:${data.aws_partition.current.partition}:iam::${var.aws_account_id}:role"
  gitops_repo          = "${var.github_owner}/${var.gitops_repository}"
  environments         = ["production"]
  terraform_apply_role = "${local.role_prefix}/voiceai-production-terraform-apply"
  terraform_plan_role  = "${local.role_prefix}/voiceai-production-terraform-plan"
}

module "network" {
  source = "../../../modules/network"

  name                    = local.name
  cidr                    = var.vpc_cidr
  azs                     = var.azs
  public_subnets          = var.public_subnets
  private_subnets         = var.private_subnets
  database_subnets        = var.database_subnets
  single_nat_gateway      = false # one NAT gateway per AZ
  interface_endpoints     = var.interface_endpoints
  flow_log_retention_days = 90
  tags                    = local.tags
}

module "admin_host" {
  source = "../../../modules/admin-host"

  name                  = local.name
  purpose               = "admin"
  vpc_id                = module.network.vpc_id
  vpc_cidr              = module.network.vpc_cidr
  subnet_id             = module.network.private_subnet_ids[0]
  database_subnet_cidrs = module.network.database_subnet_cidrs
  extra_policy_json     = data.aws_iam_policy_document.admin_host.json
  kubectl_version       = var.tool_versions.kubectl
  helm_version          = var.tool_versions.helm
  terraform_version     = var.tool_versions.terraform
  tags                  = local.tags
}

module "ci_runner" {
  source = "../../../modules/admin-host"

  name              = local.name
  purpose           = "runner"
  vpc_id            = module.network.vpc_id
  vpc_cidr          = module.network.vpc_cidr
  subnet_id         = module.network.private_subnet_ids[1]
  kubectl_version   = var.tool_versions.kubectl
  helm_version      = var.tool_versions.helm
  terraform_version = var.tool_versions.terraform
  tags              = local.tags
}

# The admin host runs scripts/db-bootstrap.sh: it reads the RDS-managed master secrets and the generated role
# passwords of the non-prod environments, nothing else.
data "aws_iam_policy_document" "admin_host" {
  statement {
    sid     = "DatabaseBootstrapSecrets"
    actions = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
    resources = concat(
      ["arn:${data.aws_partition.current.partition}:secretsmanager:${var.aws_region}:${var.aws_account_id}:secret:rds!db-*"],
      [for env in local.environments : "arn:${data.aws_partition.current.partition}:secretsmanager:${var.aws_region}:${var.aws_account_id}:secret:voiceai/${env}/database-*"],
      [for env in local.environments : "arn:${data.aws_partition.current.partition}:secretsmanager:${var.aws_region}:${var.aws_account_id}:secret:voiceai/${env}/endpoints-*"],
    )
  }
  statement {
    sid       = "DecryptViaSecretsManager"
    actions   = ["kms:Decrypt"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["secretsmanager.${var.aws_region}.amazonaws.com"]
    }
  }
  statement {
    sid       = "DescribeCluster"
    actions   = ["eks:DescribeCluster"]
    resources = ["arn:${data.aws_partition.current.partition}:eks:${var.aws_region}:${var.aws_account_id}:cluster/${local.name}"]
  }
}

module "ecr" {
  source = "../../../modules/ecr"

  repositories       = ["voiceai/backend", "voiceai/frontend"]
  keep_tagged_images = 100 # only promoted releases arrive here; 100 is the production rollback window
  force_delete       = var.allow_destroy
  tags               = local.tags
}

module "ci_roles" {
  source = "../../../modules/github-oidc-roles"

  roles = {
    # Assumed only by the production GitOps repository's promotion workflow in the protected "production" environment:
    # copies approved images from non-prod ECR by digest and verifies the digests. It can push nowhere else.
    "voiceai-production-image-promotion" = {
      description = "Production GitOps repository: copy approved images (by digest) from non-prod ECR into production ECR"
      subjects    = ["repo:${local.gitops_repo}:environment:production"]
      policy_json = data.aws_iam_policy_document.image_promotion.json
    }
    "voiceai-production-deploy-verifier" = {
      description = "Production GitOps repository: read-only verification of the production namespace"
      subjects    = ["repo:${local.gitops_repo}:environment:verify-production"]
      policy_json = data.aws_iam_policy_document.verifier.json
    }
  }
  tags = local.tags
}

data "aws_iam_policy_document" "image_promotion" {
  statement {
    sid       = "RegistryLogin"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid       = "ReadApprovedSourceImages"
    actions   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability", "ecr:DescribeImages"]
    resources = var.nonprod_ecr_repository_arns
  }
  statement {
    sid = "WriteProductionImages"
    actions = [
      "ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:DescribeImages",
      "ecr:InitiateLayerUpload", "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage",
    ]
    resources = values(module.ecr.repository_arns)
  }
}

data "aws_iam_policy_document" "verifier" {
  statement {
    sid       = "DescribeCluster"
    actions   = ["eks:DescribeCluster"]
    resources = ["arn:${data.aws_partition.current.partition}:eks:${var.aws_region}:${var.aws_account_id}:cluster/${local.name}"]
  }
}

module "eks" {
  source = "../../../modules/eks-cluster"

  name                         = local.name
  kubernetes_version           = var.kubernetes_version
  vpc_id                       = module.network.vpc_id
  private_subnet_ids           = module.network.private_subnet_ids
  endpoint_public_access       = var.endpoint_public_access
  endpoint_public_access_cidrs = var.endpoint_public_access_cidrs
  api_access_security_group_ids = [
    module.admin_host.security_group_id,
    module.ci_runner.security_group_id,
  ]

  # The platform layer (Helm) runs as the Terraform apply role; operators work from the admin host or break-glass SSO.
  cluster_admin_role_arns    = concat([local.terraform_apply_role, module.admin_host.role_arn], var.break_glass_admin_role_arns)
  cluster_viewer_role_arns   = [local.terraform_plan_role]
  namespace_viewer_role_arns = concat([module.ci_roles.role_arns["voiceai-production-deploy-verifier"]], var.viewer_role_arns)
  application_namespaces     = local.environments

  node_groups                      = var.node_groups
  control_plane_log_retention_days = 365
  deletion_protection              = !var.allow_destroy
  tags                             = local.tags
}

module "budget" {
  source = "../../../modules/budget"

  name              = "${local.name}-monthly"
  monthly_limit_usd = var.monthly_budget_usd
  alert_emails      = var.budget_alert_emails
  tags              = local.tags
}
