# EKS cluster with EC2 managed node groups (terraform-aws-modules/eks). Access is managed with EKS access entries
# (authentication mode API; no aws-auth ConfigMap). Managed add-ons: VPC CNI (with network-policy enforcement),
# CoreDNS, kube-proxy, EKS Pod Identity Agent and the EBS CSI driver. Everything installed with Helm lives in the
# platform layer (modules/eks-platform), so cluster creation never depends on reaching the Kubernetes API.

data "aws_partition" "current" {}

locals {
  admin_entries = {
    for i, arn in var.cluster_admin_role_arns : "admin-${i}" => {
      principal_arn = arn
      policy_associations = {
        admin = {
          policy_arn   = "arn:${data.aws_partition.current.partition}:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"
          access_scope = { type = "cluster" }
        }
      }
    }
  }
  # Cluster-wide read access including Secrets (helm release state): the Terraform plan role of the platform layer.
  cluster_viewer_entries = {
    for i, arn in var.cluster_viewer_role_arns : "cluster-viewer-${i}" => {
      principal_arn = arn
      policy_associations = {
        view = {
          policy_arn   = "arn:${data.aws_partition.current.partition}:eks::aws:cluster-access-policy/AmazonEKSAdminViewPolicy"
          access_scope = { type = "cluster" }
        }
      }
    }
  }
  viewer_entries = {
    for i, arn in var.namespace_viewer_role_arns : "viewer-${i}" => {
      principal_arn = arn
      policy_associations = {
        view = {
          policy_arn   = "arn:${data.aws_partition.current.partition}:eks::aws:cluster-access-policy/AmazonEKSViewPolicy"
          access_scope = { type = "namespace", namespaces = var.application_namespaces }
        }
      }
    }
  }
}

module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "21.30.2"

  name               = var.name
  kubernetes_version = var.kubernetes_version

  vpc_id                   = var.vpc_id
  subnet_ids               = var.private_subnet_ids
  control_plane_subnet_ids = var.private_subnet_ids

  # The API endpoint is private; administration and the platform layer run from inside the VPC (modules/admin-host,
  # SSM). Public access exists only as an explicit, CIDR-restricted opt-in for non-production.
  endpoint_private_access      = true
  endpoint_public_access       = var.endpoint_public_access
  endpoint_public_access_cidrs = var.endpoint_public_access ? var.endpoint_public_access_cidrs : []

  # The admin host and the self-hosted runner reach the private endpoint from their own security groups.
  security_group_additional_rules = {
    for i, sg in var.api_access_security_group_ids : "api-from-${i}" => {
      description              = "Kubernetes API from an operator/runner host"
      protocol                 = "tcp"
      from_port                = 443
      to_port                  = 443
      type                     = "ingress"
      source_security_group_id = sg
    }
  }

  authentication_mode                      = "API"
  enable_cluster_creator_admin_permissions = false
  access_entries                           = merge(local.admin_entries, local.cluster_viewer_entries, local.viewer_entries)

  enabled_log_types                      = ["api", "audit", "authenticator"]
  cloudwatch_log_group_retention_in_days = var.control_plane_log_retention_days
  deletion_protection                    = var.deletion_protection

  addons = {
    vpc-cni = {
      before_compute = true
      # Enforce Kubernetes NetworkPolicies with the VPC CNI's eBPF network-policy agent.
      configuration_values = jsonencode({ enableNetworkPolicy = "true" })
    }
    eks-pod-identity-agent = {
      before_compute = true
    }
    kube-proxy = {}
    coredns    = {}
    aws-ebs-csi-driver = {
      pod_identity_association = [{
        role_arn        = aws_iam_role.ebs_csi.arn
        service_account = "ebs-csi-controller-sa"
      }]
    }
  }

  eks_managed_node_groups = {
    for name, group in var.node_groups : name => {
      ami_type       = "AL2023_x86_64_STANDARD"
      instance_types = group.instance_types
      capacity_type  = group.capacity_type
      min_size       = group.min_size
      max_size       = group.max_size
      # Only the initial size: the module ignores later changes, so Terraform never resets what Cluster Autoscaler set.
      desired_size = group.desired_size
      labels       = merge({ "voiceai.io/node-group" = name }, group.labels)
      update_config = {
        max_unavailable_percentage = 33
      }
      block_device_mappings = {
        xvda = {
          device_name = "/dev/xvda"
          ebs = {
            volume_size           = group.disk_size_gb
            volume_type           = "gp3"
            encrypted             = true
            delete_on_termination = true
          }
        }
      }
      # IMDSv2 only, hop limit 1: pods cannot reach the node's instance role; they use EKS Pod Identity.
      metadata_options = {
        http_endpoint               = "enabled"
        http_tokens                 = "required"
        http_put_response_hop_limit = 1
      }
    }
  }

  tags = var.tags
}

# EBS CSI driver (Alloy's queue volumes): its own role through Pod Identity, not the node role.
data "aws_iam_policy_document" "pod_identity_trust" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]
    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "ebs_csi" {
  name               = "${var.name}-ebs-csi"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust.json
  tags               = var.tags
}

resource "aws_iam_role_policy_attachment" "ebs_csi" {
  role       = aws_iam_role.ebs_csi.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AmazonEBSCSIDriverPolicy"
}
