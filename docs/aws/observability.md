# Monitoring, alerting and telemetry

## What is collected (and from where)
| Signal | Source | Destination |
|---|---|---|
| Application traces, metrics, logs | OpenTelemetry in every Python process (unchanged), resource attributes now include `service.version` = release id, `deployment.environment`, `k8s.namespace.name`, `k8s.pod.name`, `k8s.node.name`, `vcs.ref.head.revision` | namespace Alloy → Grafana Cloud |
| Alloy's own health (`otelcol_exporter_queue_size`, `…_queue_capacity`, `…_send_failed_*`, `…_enqueue_failed_*`, receiver refused counts, memory) | `prometheus.exporter.self` in each Alloy | Grafana Cloud |
| Kubernetes state: restarts, OOMKilled, pod phase/readiness, Deployment/StatefulSet replicas and generations, Job success/failure, HPA, PVC, node conditions | kube-state-metrics → cluster-metrics Alloy (platform) | Grafana Cloud (`service.namespace=voiceai-platform`, `k8s.cluster.name`) |
| Container CPU, memory, CPU throttling | kubelet cAdvisor via the API server proxy → cluster-metrics Alloy | Grafana Cloud |
| RDS: CPU, free storage, freeable memory, connections | CloudWatch | CloudWatch alarms → SNS e-mail (Terraform) |
| ElastiCache: memory %, evictions, engine CPU, connections | CloudWatch | CloudWatch alarms → SNS |
| ALB target 5xx | CloudWatch | alarm (after `create_dns_record`) |
| Postgres slow queries (> 1 s) and lock waits | Postgres log (`log_min_duration_statement`, `log_lock_waits`) | CloudWatch Logs |
| Valkey slow log | ElastiCache log delivery | CloudWatch Logs |
| EKS control plane (api, audit, authenticator) | EKS | CloudWatch Logs |
| VPC rejected flows | VPC flow logs | CloudWatch Logs |

Optional: Grafana Cloud's AWS integration (CloudWatch metrics in Grafana: ALB target health/latency, RDS, ElastiCache)
needs an IAM role trusted by Grafana Cloud's account with an external ID — create it from the Grafana Cloud UI's
CloudFormation/Terraform snippet in each account; not created here because its trust principal is Grafana's.

## Requirement → metric
| Monitored | Metric / log |
|---|---|
| API throughput, errors, latency | `http.server.request.duration` (OTel FastAPI, per route/status) |
| WebSocket connectivity | `voiceai_ws_connections`, `voiceai_ws_rejected_total`, `voiceai_ws_closed_total` |
| Pod restarts, CPU/memory, deployment health | `kube_pod_container_status_restarts_total`, `kube_pod_container_status_last_terminated_reason`, `container_cpu_usage_seconds_total`, `container_memory_working_set_bytes`, `kube_deployment_status_replicas_unavailable` |
| ALB target health | CloudWatch `HTTPCode_Target_5XX_Count` alarm; `UnHealthyHostCount` via the Grafana AWS integration |
| Postgres connections, slow queries, locks | CloudWatch `DatabaseConnections` alarm; slow-query and lock-wait log lines; `db.client` spans |
| Redis latency, memory, evictions | CloudWatch alarms; `redis` client spans |
| Celery queue depth, oldest task age, retries, failures | `voiceai_ingestion_queue_depth`, `voiceai_ingestion_queue_wait`, `voiceai_ingestion_jobs_total{result}` |
| Outbox backlog, dispatcher failures | `voiceai_outbox_pending`, `voiceai_outbox_oldest_age_seconds`, `voiceai_outbox_dispatched_total{result}` |
| Voice worker availability, active calls | `lk_agents_*` worker metrics, `voiceai_calls_by_state`, `voiceai_voice_jobs_total`; readiness of `voiceai-voice` |
| AI response latency, interrupted calls, handoff success | `voiceai_reply_latency`, `voiceai_calls_ended_total{reason}`, `voiceai_handoff_completed_total` / `_failed_total`, `voiceai_handoff_time_to_human` |
| Ingestion duration | `voiceai_ingestion_stage_duration` |
| Alloy export failures, queue use, dropped telemetry | `otelcol_exporter_send_failed_*`, `otelcol_exporter_queue_size / otelcol_exporter_queue_capacity`, `otelcol_exporter_enqueue_failed_*` |

Dashboards (`infra/grafana/dashboards/cloud`) and the eight alert rules (`infra/grafana/alerts.py`) are unchanged and
work with the new environment labels (the *Environment* selector separates dev, qa, staging and production). Add
these rules for the cluster (same file, same approach) when the cluster metrics arrive:
`increase(kube_pod_container_status_restarts_total{namespace="production"}[15m]) > 3`,
`kube_deployment_status_replicas_unavailable{namespace="production"} > 0 for 10m`,
`max(otelcol_exporter_queue_size / otelcol_exporter_queue_capacity) > 0.8 for 10m`.
Release notifications: the GitOps commit statuses and the GitHub deployment pull requests; Argo CD Notifications can
also post to Slack (add a `service.slack` notifier and subscribe the Applications).

## Grafana Alloy on EKS
- One Alloy per environment (StatefulSet, 1 replica) with `files/config.alloy`: OTLP receiver (only the namespace's
  workloads may connect), memory limiter (`ALLOY_MEMORY_LIMIT_MIB` < container limit), attribute redaction (same
  expression as the services' `SECRET_KEY`; a unit test compares them), batching, OTLP/HTTP export with gzip, retry up
  to `RETRY_MAX_ELAPSED` (1 h), and a **file-backed sending queue on the EBS volume** (`ALLOY_QUEUE_DIR` =
  `/var/lib/alloy/queue` on the PVC; `otelcol.storage.file` needs `--stability.level=public-preview`).
- Queue: `ALLOY_QUEUE_SIZE` (20 000 batches) on a 5 GiB encrypted gp3 volume; when full, new data is dropped
  (`block_on_overflow = false`) so applications are never blocked; drops are visible as enqueue failures.
- Limits of one replica: while it restarts (seconds) the services' exporters retry from memory and may drop on long
  outages; the EBS volume is zonal, so after an AZ failure the pod stays Pending until the AZ returns (data accepted
  before the failure is kept on the volume). An HA design runs 2+ collector replicas behind the Service with a
  queue per replica (or a load-balancing exporter tier) and accepts duplicates on failover — not needed at this scale.
- Telemetry failure never takes the application down: export is asynchronous with bounded queues, `/api/health`
  only reports telemetry state, liveness/readiness ignore it.
- Privacy: phone numbers, transcripts, audio, document text, tokens, auth headers and WebSocket tickets are removed in
  the services and again in Alloy.
