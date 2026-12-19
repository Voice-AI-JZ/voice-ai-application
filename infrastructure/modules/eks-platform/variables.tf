variable "account_group" {
  description = "nonprod or production (role and resource names)."
  type        = string
}

variable "cluster_name" {
  description = "EKS cluster name."
  type        = string
}

variable "vpc_id" {
  description = "VPC id (AWS Load Balancer Controller)."
  type        = string
}

variable "aws_region" {
  description = "AWS region."
  type        = string
}

variable "environments" {
  description = "Application namespaces on this cluster and their quotas (non-prod: dev, qa, staging; production: production)."
  type = map(object({
    quota = object({
      requestsCpu            = string
      requestsMemory         = string
      limitsCpu              = string
      limitsMemory           = string
      pods                   = string
      persistentVolumeClaims = string
      requestsStorage        = string
    })
  }))
}

variable "gitops_repository_url" {
  description = "HTTPS URL of the GitOps repository Argo CD reads (non-prod or production repository)."
  type        = string
}

variable "high_availability" {
  description = "Two replicas of the controllers and Argo CD (redis-ha); production."
  type        = bool
}

variable "enable_cluster_metrics" {
  description = "Install the cluster-metrics Alloy (needs voiceai/platform/grafana-cloud populated)."
  type        = bool
  default     = true
}

variable "viewer_group" {
  description = "Kubernetes group (from EKS access entries) with read-only access to app namespaces and Argo CD."
  type        = string
  default     = "voiceai:viewers"
}

variable "argocd_admin_group" {
  description = "Group with Argo CD admin rights once SSO is configured."
  type        = string
  default     = "voiceai:argocd-admins"
}

variable "chart_versions" {
  description = "Pinned Helm chart versions (verified against the chart repositories on 2026-12-18)."
  type = object({
    aws_load_balancer_controller = string
    external_secrets             = string
    metrics_server               = string
    cluster_autoscaler           = string
    argo_cd                      = string
    kube_state_metrics           = string
    alloy                        = string
  })
  default = {
    aws_load_balancer_controller = "3.8.0"
    external_secrets             = "2.15.0"
    metrics_server               = "3.14.0"
    cluster_autoscaler           = "9.61.0"
    argo_cd                      = "10.20.12"
    kube_state_metrics           = "9.2.0"
    alloy                        = "1.17.0"
  }
}

variable "tags" {
  description = "Tags for AWS resources."
  type        = map(string)
  default     = {}
}

variable "allow_destroy" {
  description = "Teardown: platform secrets deleted without recovery window (so a re-provisioning can reuse the names), shortest KMS deletion window."
  type        = bool
  default     = false
}
