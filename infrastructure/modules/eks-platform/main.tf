# Kubernetes platform of one cluster, installed by Terraform (Helm releases) once EKS exists. Argo CD then owns the
# application; Terraform never manages application workloads. Controllers get their AWS permissions through EKS Pod
# Identity (one role each). Chart versions are pinned (variables.tf).

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  partition  = data.aws_partition.current.partition
  account_id = data.aws_caller_identity.current.account_id
  name       = "voiceai-${var.account_group}"
  role_arn   = "arn:${local.partition}:iam::${local.account_id}:role"
}

# ---------- IAM for controllers (EKS Pod Identity) ----------
data "aws_iam_policy_document" "pod_identity_trust" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]
    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/eks-cluster-name"
      values   = [var.cluster_name]
    }
  }
}

resource "aws_iam_role" "lbc" {
  name               = "${local.name}-aws-load-balancer-controller"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust.json
  tags               = var.tags
}

# The controller's official policy for the pinned version (policies/aws-load-balancer-controller.json, from
# kubernetes-sigs/aws-load-balancer-controller v3.8.0 docs/install/iam_policy.json).
resource "aws_iam_role_policy" "lbc" {
  name   = "aws-load-balancer-controller"
  role   = aws_iam_role.lbc.id
  policy = file("${path.module}/policies/aws-load-balancer-controller.json")
}

resource "aws_eks_pod_identity_association" "lbc" {
  cluster_name    = var.cluster_name
  namespace       = "kube-system"
  service_account = "aws-load-balancer-controller"
  role_arn        = aws_iam_role.lbc.arn
}

data "aws_iam_policy_document" "cluster_autoscaler" {
  #checkov:skip=CKV_AWS_356:Describe* calls have no resource-level permissions; scaling actions are limited by the cluster tag condition
  statement {
    sid = "Describe"
    actions = [
      "autoscaling:DescribeAutoScalingGroups", "autoscaling:DescribeAutoScalingInstances",
      "autoscaling:DescribeLaunchConfigurations", "autoscaling:DescribeScalingActivities", "autoscaling:DescribeTags",
      "ec2:DescribeImages", "ec2:DescribeInstanceTypes", "ec2:DescribeLaunchTemplateVersions",
      "ec2:GetInstanceTypesFromInstanceRequirements", "eks:DescribeNodegroup",
    ]
    resources = ["*"]
  }
  statement {
    sid       = "ScaleOwnNodeGroupsOnly"
    actions   = ["autoscaling:SetDesiredCapacity", "autoscaling:TerminateInstanceInAutoScalingGroup"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/k8s.io/cluster-autoscaler/${var.cluster_name}"
      values   = ["owned"]
    }
  }
}

resource "aws_iam_role" "cluster_autoscaler" {
  name               = "${local.name}-cluster-autoscaler"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust.json
  tags               = var.tags
}

resource "aws_iam_role_policy" "cluster_autoscaler" {
  name   = "cluster-autoscaler"
  role   = aws_iam_role.cluster_autoscaler.id
  policy = data.aws_iam_policy_document.cluster_autoscaler.json
}

resource "aws_eks_pod_identity_association" "cluster_autoscaler" {
  cluster_name    = var.cluster_name
  namespace       = "kube-system"
  service_account = "cluster-autoscaler"
  role_arn        = aws_iam_role.cluster_autoscaler.arn
}

# External Secrets controller: may only assume the per-environment read roles and the platform read role.
data "aws_iam_policy_document" "eso" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]
    resources = concat(
      [for env in keys(var.environments) : "${local.role_arn}/voiceai-${env}-external-secrets"],
      [aws_iam_role.platform_secrets.arn],
    )
  }
}

resource "aws_iam_role" "eso" {
  name               = "${local.name}-external-secrets-controller"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust.json
  tags               = var.tags
}

resource "aws_iam_role_policy" "eso" {
  name   = "assume-store-roles"
  role   = aws_iam_role.eso.id
  policy = data.aws_iam_policy_document.eso.json
}

resource "aws_eks_pod_identity_association" "eso" {
  cluster_name    = var.cluster_name
  namespace       = "external-secrets"
  service_account = "external-secrets"
  role_arn        = aws_iam_role.eso.arn
}

# ---------- platform secrets (Argo CD repository/notification credentials, cluster metrics) ----------

data "aws_iam_policy_document" "platform_key" {
  #checkov:skip=CKV_AWS_109:Key policy: "*" is this key only; root delegation to IAM is the AWS default key policy
  #checkov:skip=CKV_AWS_111:Key policy: "*" is this key only; who may use it is decided by IAM policies
  #checkov:skip=CKV_AWS_356:Key policy: "*" is this key only
  # The account's IAM policies decide who may use the key (the AWS default key policy, stated explicitly).
  statement {
    sid       = "AccountIamControl"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:root"]
    }
  }
}

resource "aws_kms_key" "platform" {
  description             = "${local.name} platform secrets"
  policy                  = data.aws_iam_policy_document.platform_key.json
  enable_key_rotation     = true
  deletion_window_in_days = var.allow_destroy ? 7 : 30
  tags                    = var.tags
}

locals {
  platform_secrets = {
    argocd-repository    = "GitHub App with contents:read on the GitOps repository: {GITHUB_APP_ID, GITHUB_APP_INSTALLATION_ID, GITHUB_APP_PRIVATE_KEY}"
    argocd-notifications = "GitHub App with commit statuses:write on the GitOps repository: {GITHUB_APP_ID, GITHUB_APP_INSTALLATION_ID, GITHUB_APP_PRIVATE_KEY}"
    grafana-cloud        = "Grafana Cloud OTLP write credentials for cluster metrics: {GRAFANA_CLOUD_OTLP_ENDPOINT, GRAFANA_CLOUD_INSTANCE_ID, GRAFANA_CLOUD_API_TOKEN}"
  }
}

resource "aws_secretsmanager_secret" "platform" {
  #checkov:skip=CKV2_AWS_57:GitHub App keys and Grafana tokens are issued and rotated by those services (populate-secrets.sh)
  for_each                = local.platform_secrets
  name                    = "voiceai/platform/${each.key}"
  description             = each.value
  kms_key_id              = aws_kms_key.platform.arn
  recovery_window_in_days = var.allow_destroy ? 0 : 30
  tags                    = var.tags
}

data "aws_iam_policy_document" "platform_secrets_trust" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]
    principals {
      type        = "AWS"
      identifiers = [aws_iam_role.eso.arn]
    }
  }
}

resource "aws_iam_role" "platform_secrets" {
  name               = "${local.name}-platform-secrets"
  assume_role_policy = data.aws_iam_policy_document.platform_secrets_trust.json
  tags               = var.tags
}

data "aws_iam_policy_document" "platform_secrets" {
  statement {
    actions   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
    resources = [for s in aws_secretsmanager_secret.platform : s.arn]
  }
  statement {
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.platform.arn]
  }
}

resource "aws_iam_role_policy" "platform_secrets" {
  name   = "read-platform-secrets"
  role   = aws_iam_role.platform_secrets.id
  policy = data.aws_iam_policy_document.platform_secrets.json
}

# ---------- Helm releases ----------
resource "helm_release" "aws_load_balancer_controller" {
  name       = "aws-load-balancer-controller"
  repository = "https://aws.github.io/eks-charts"
  chart      = "aws-load-balancer-controller"
  version    = var.chart_versions.aws_load_balancer_controller
  namespace  = "kube-system"
  wait       = true
  timeout    = 600

  values = [yamlencode({
    clusterName  = var.cluster_name
    region       = var.aws_region
    vpcId        = var.vpc_id
    replicaCount = 2
    serviceAccount = {
      create = true
      name   = "aws-load-balancer-controller"
    }
    podDisruptionBudget         = { maxUnavailable = 1 }
    enableServiceMutatorWebhook = false
    resources = {
      requests = { cpu = "50m", memory = "128Mi" }
      limits   = { memory = "256Mi" }
    }
  })]

  depends_on = [aws_eks_pod_identity_association.lbc]
}

resource "helm_release" "external_secrets" {
  name             = "external-secrets"
  repository       = "https://charts.external-secrets.io"
  chart            = "external-secrets"
  version          = var.chart_versions.external_secrets
  namespace        = "external-secrets"
  create_namespace = true
  wait             = true
  timeout          = 600

  values = [yamlencode({
    installCRDs  = true
    replicaCount = var.high_availability ? 2 : 1
    serviceAccount = {
      create = true
      name   = "external-secrets"
    }
    resources = {
      requests = { cpu = "25m", memory = "96Mi" }
      limits   = { memory = "256Mi" }
    }
  })]

  depends_on = [aws_eks_pod_identity_association.eso]
}

resource "helm_release" "metrics_server" {
  name       = "metrics-server"
  repository = "https://kubernetes-sigs.github.io/metrics-server/"
  chart      = "metrics-server"
  version    = var.chart_versions.metrics_server
  namespace  = "kube-system"
  wait       = true

  values = [yamlencode({
    replicas            = var.high_availability ? 2 : 1
    podDisruptionBudget = { enabled = var.high_availability, maxUnavailable = 1 }
  })]
}

resource "helm_release" "cluster_autoscaler" {
  name       = "cluster-autoscaler"
  repository = "https://kubernetes.github.io/autoscaler"
  chart      = "cluster-autoscaler"
  version    = var.chart_versions.cluster_autoscaler
  namespace  = "kube-system"
  wait       = true

  values = [yamlencode({
    cloudProvider = "aws"
    awsRegion     = var.aws_region
    autoDiscovery = { clusterName = var.cluster_name }
    rbac = {
      serviceAccount = { create = true, name = "cluster-autoscaler" }
    }
    extraArgs = {
      "balance-similar-node-groups"   = true
      "expander"                      = "least-waste"
      "skip-nodes-with-local-storage" = false
      "scale-down-unneeded-time"      = "10m"
      # Voice and ingestion pods are annotated safe-to-evict=false: their nodes are never scaled down under them.
      "max-graceful-termination-sec" = 600
    }
    resources = {
      requests = { cpu = "50m", memory = "128Mi" }
      limits   = { memory = "512Mi" }
    }
  })]

  depends_on = [aws_eks_pod_identity_association.cluster_autoscaler]
}

resource "helm_release" "argocd" {
  name             = "argo-cd"
  repository       = "https://argoproj.github.io/argo-helm"
  chart            = "argo-cd"
  version          = var.chart_versions.argo_cd
  namespace        = "argocd"
  create_namespace = true
  wait             = true
  timeout          = 900

  values = [file("${path.module}/argocd-values.yaml"), yamlencode({
    controller     = { replicas = 1 }
    server         = { replicas = var.high_availability ? 2 : 1, service = { type = "ClusterIP" } }
    repoServer     = { replicas = var.high_availability ? 2 : 1 }
    applicationSet = { replicas = var.high_availability ? 2 : 1 }
    redis-ha       = { enabled = var.high_availability }
    redis          = { enabled = !var.high_availability }
    configs = {
      rbac = {
        "policy.default" = ""
        "policy.csv"     = "g, ${var.argocd_admin_group}, role:admin\ng, ${var.viewer_group}, role:readonly\n"
        scopes           = "[groups]"
      }
    }
  })]
}

resource "helm_release" "platform_baseline" {
  name      = "platform-baseline"
  chart     = "${path.module}/../../charts/platform-baseline"
  namespace = "kube-system"
  wait      = true

  values = [yamlencode({
    region      = var.aws_region
    viewerGroup = var.viewer_group
    environments = [for env, cfg in var.environments : {
      name           = env
      secretsRoleArn = "${local.role_arn}/voiceai-${env}-external-secrets"
      quota          = cfg.quota
    }]
    platform = {
      secretsRoleArn      = aws_iam_role.platform_secrets.arn
      argocdNamespace     = "argocd"
      monitoringNamespace = "monitoring"
      gitopsRepositoryUrl = var.gitops_repository_url
      secrets = {
        argocdRepository    = aws_secretsmanager_secret.platform["argocd-repository"].name
        argocdNotifications = aws_secretsmanager_secret.platform["argocd-notifications"].name
        grafanaCloud        = aws_secretsmanager_secret.platform["grafana-cloud"].name
      }
    }
  })]

  # The baseline creates ClusterSecretStores and ExternalSecrets (CRDs from external-secrets) in argocd's namespace.
  depends_on = [helm_release.external_secrets, helm_release.argocd]
}

resource "helm_release" "kube_state_metrics" {
  name       = "kube-state-metrics"
  repository = "https://prometheus-community.github.io/helm-charts"
  chart      = "kube-state-metrics"
  version    = var.chart_versions.kube_state_metrics
  namespace  = "monitoring"
  wait       = true

  depends_on = [helm_release.platform_baseline] # creates the monitoring namespace
}

resource "helm_release" "cluster_metrics" {
  count      = var.enable_cluster_metrics ? 1 : 0
  name       = "cluster-metrics"
  repository = "https://grafana.github.io/helm-charts"
  chart      = "alloy"
  version    = var.chart_versions.alloy
  namespace  = "monitoring"
  wait       = true

  values = [yamlencode({
    controller = { type = "deployment", replicas = 1 }
    alloy = {
      configMap = { create = true, content = file("${path.module}/cluster-metrics.alloy") }
      envFrom   = [{ secretRef = { name = "grafana-cloud" } }]
      extraEnv  = [{ name = "CLUSTER_NAME", value = var.cluster_name }]
      resources = {
        requests = { cpu = "50m", memory = "192Mi" }
        limits   = { memory = "512Mi" }
      }
    }
  })]

  depends_on = [helm_release.kube_state_metrics]
}
