# voiceai Helm chart

The canonical application chart. One chart, one Kubernetes workload per process, all from two images (backend,
frontend) plus the pinned upstream Grafana Alloy image. Argo CD renders it from the **chart snapshot** stored with each
release in the GitOps repositories; nobody runs `helm upgrade` against a cluster.

| Component | Kind | Command / image | Service | Probes | Shutdown |
|---|---|---|---|---|---|
| `api` | Deployment + HPA + PDB | `uvicorn app.main:app --workers=1 …` (backend) | ClusterIP :8000 (ALB IP targets) | startup/liveness `/api/health/live`, readiness `/api/health` | preStop sleep 15 s (ALB deregistration), then uvicorn closes WebSockets after `gracefulShutdownSeconds` |
| `frontend` | Deployment + PDB | nginx (frontend image), `/runtime-config.js` from a ConfigMap | ClusterIP :8080 (ALB, sticky) | `/healthz` | preStop sleep 10 s |
| `voice` | Deployment + PDB | `python -m app.workers.voice_agent start` | none | startup/liveness `:8081/worker`, readiness `:8081/` (registered with LiveKit) | LiveKit drain (`drainTimeoutSeconds`), grace = drain + margin; `safe-to-evict: false` |
| `ingestion` | Deployment + PDB | `celery … worker --queues=ingestion` | none | none (see `workers.yaml`) | Celery warm shutdown; grace ≥ the 1800 s hard task limit |
| `dispatcher` | Deployment | `python -m app.workers.dispatcher` | none | liveness: heartbeat file < 2 min old | ends after the current iteration |
| `alloy` | StatefulSet (1) + encrypted EBS PVC | `grafana/alloy@sha256:…` + `files/config.alloy` | ClusterIP :4317/:4318 | `/-/ready`, `/-/healthy` | flushes; the on-disk queue survives |
| `migrations` | Job, Argo CD **PreSync** | `python -m app.scripts.release` (migrator DB role) | – | – | `activeDeadlineSeconds`, failure stops the sync |
| `smoke` | Job, Argo CD **PostSync** | `python -m app.scripts.smoke` | – | – | failure marks the sync failed |

Secrets: one `ExternalSecret` per workload (only the keys it uses) from the environment's Terraform-owned
`ClusterSecretStore`. The chart never contains secret values; `values.schema.json` refuses images without a digest.

## Values
`values.yaml` documents every value. Per environment the GitOps repositories provide `values.yaml` (human-owned:
hostnames, CIDRs, sizes, ARNs) and `release.values.yaml` (generated: release id, git SHA, image digests). The files in
`ci/` mirror them with placeholders for validation.

## Validate
```bash
deploy/scripts/validate-chart.sh                       # lint + render + kubeconform + checkov for all four environments
cd backend && uv run pytest ../deploy/helm/voiceai/tests  # chart invariants (digests, hooks, grace periods, routes, policies)
```

## Ownership boundaries
The chart owns everything inside the environment namespace except: the namespace itself, its default-deny
NetworkPolicy, ResourceQuota, LimitRange, RBAC for people, and the ClusterSecretStore (platform baseline, Terraform);
the IAM roles and Pod Identity associations for `voiceai-api`, `voiceai-ingestion`, `voiceai-dispatcher` (Terraform,
`data-<env>`); the ALB itself (AWS Load Balancer Controller, from the Ingress). `spec.replicas` of the api belongs to
the HPA. See `docs/aws/ownership.md`.
