# Kubernetes platform of the production cluster: controllers, Argo CD, namespaces and their baseline. Separate state from the
# foundation so that creating the cluster never depends on reaching its API, and this layer refuses to run until the
# cluster is ACTIVE.

data "terraform_remote_state" "foundation" {
  backend = "s3"
  config = {
    bucket = var.state_bucket
    key    = "production/foundation/terraform.tfstate"
    region = var.aws_region
  }
}

locals {
  foundation = data.terraform_remote_state.foundation.outputs

  quota_production = { requestsCpu = "16", requestsMemory = "40Gi", limitsCpu = "48", limitsMemory = "96Gi", pods = "150", persistentVolumeClaims = "6", requestsStorage = "100Gi" }
}

data "aws_eks_cluster" "this" {
  name = local.foundation.cluster_name
}

resource "terraform_data" "cluster_ready" {
  input = data.aws_eks_cluster.this.status

  lifecycle {
    precondition {
      condition     = data.aws_eks_cluster.this.status == "ACTIVE"
      error_message = "The EKS cluster is not ACTIVE yet; apply the foundation layer first and wait for it."
    }
  }
}

module "platform" {
  source = "../../../modules/eks-platform"

  allow_destroy         = var.allow_destroy
  account_group         = local.account_group
  cluster_name          = local.foundation.cluster_name
  vpc_id                = local.foundation.vpc_id
  aws_region            = var.aws_region
  gitops_repository_url = var.gitops_repository_url
  high_availability     = true
  environments = {
    production = { quota = local.quota_production }
  }
  tags = local.tags

  depends_on = [terraform_data.cluster_ready]
}
