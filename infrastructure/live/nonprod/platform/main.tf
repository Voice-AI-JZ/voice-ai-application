# Kubernetes platform of the nonprod cluster: controllers, Argo CD, namespaces and their baseline. Separate state from the
# foundation so that creating the cluster never depends on reaching its API, and this layer refuses to run until the
# cluster is ACTIVE.

data "terraform_remote_state" "foundation" {
  backend = "s3"
  config = {
    bucket = var.state_bucket
    key    = "nonprod/foundation/terraform.tfstate"
    region = var.aws_region
  }
}

locals {
  foundation = data.terraform_remote_state.foundation.outputs

  quota_small  = { requestsCpu = "4", requestsMemory = "10Gi", limitsCpu = "16", limitsMemory = "24Gi", pods = "50", persistentVolumeClaims = "4", requestsStorage = "40Gi" }
  quota_medium = { requestsCpu = "6", requestsMemory = "14Gi", limitsCpu = "24", limitsMemory = "36Gi", pods = "60", persistentVolumeClaims = "4", requestsStorage = "40Gi" }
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
  high_availability     = false
  environments = {
    dev     = { quota = local.quota_small }
    qa      = { quota = local.quota_small }
    staging = { quota = local.quota_medium }
  }
  tags = local.tags

  depends_on = [terraform_data.cluster_ready]
}
