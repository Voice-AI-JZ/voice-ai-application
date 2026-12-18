# Next steps (deliberately not implemented now)

## Scaling
- **Voice workers by active calls**: export `voiceai_calls_by_state{state="ai_active"}` per pod (or LiveKit's worker load
  `lk_agents_worker_load`) to an autoscaler (KEDA with the Prometheus/OTLP scaler reading Grafana Cloud, or an HPA on
  a custom metric via an adapter). Scale-down stays safe because SIGTERM drains.
- **Celery by queue length**: KEDA's Redis list scaler on the `ingestion` list (TLS + AUTH from a ClusterSecretStore
  secret) — scale from 0 in dev/qa.
- **Karpenter** instead of Cluster Autoscaler for faster, bin-packed node provisioning and Spot for non-prod.
- **Multi-architecture images** (arm64/Graviton nodes): build with `docker buildx --platform linux/amd64,linux/arm64`
  (native arm64 runners), keep the index digest in the manifest; `crane copy` already copies indexes intact.
- **Security Groups for Pods** to give each environment's pods their own security group (RDS/ElastiCache would then
  admit only their own environment at the network layer, not only through credentials).
- **external-dns** to manage the ALB alias records from the Ingress instead of the second Terraform apply.

## Progressive delivery
- **Argo Rollouts**: replace the api/frontend Deployments with Rollouts (canary 10 % → 50 % → 100 % with ALB weighted
  target groups, which the AWS Load Balancer Controller supports), analysis templates on `http.server.request.duration`
  error rate and p95 from Grafana Cloud, automatic abort. Voice stays a Deployment (draining already protects calls).
  The chart would gain a `rollout.enabled` switch; Argo CD needs the Rollouts health checks (built in).
- **Kargo** for promotions: Warehouses subscribe to the non-prod ECR (new digests) and the chart source; Stages
  dev → qa → staging → production with verification (the smoke Job as an AnalysisTemplate); Promotion steps write the
  same `environments/<env>` files `releasectl` writes today, so the repository layout stays. Production promotion would
  still open a pull request in the production GitOps repository and the image copy would become a Kargo step.
- **Supply-chain**: sign images with cosign (keyless, GitHub OIDC) in the release workflow, attach SBOMs (`buildx --sbom`)
  and verify signatures at admission (Kyverno or the AWS Signer + ECR) before production.
- **WAF** on the ALB (`ingress.wafv2AclArn` is already a chart value) with rate-based rules for `/api/auth/login` and
  `/api/calls/start`.
