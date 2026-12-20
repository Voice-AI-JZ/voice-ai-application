# Runbooks: rollback, recovery, troubleshooting, disaster recovery

All commands run on the admin host of the account (`aws ssm start-session --target <admin_host_instance_id>`), where
`kubectl` talks to the private API. Argo CD UI: `kubectl -n argocd port-forward svc/argo-cd-argocd-server 8080:443`
in a session with port forwarding (`aws ssm start-session --document-name AWS-StartPortForwardingSession …`).

## Application rollback (GitOps)
1. Decide whether a rollback is safe (all must be true, otherwise **fix forward**):
   - the migrations of the newer release were *expand-only* (the older release still works on the newer schema; no
     downgrade is ever run);
   - no data was written in a shape the older release cannot read;
   - Celery tasks queued by the newer release can be processed by the older one (`voiceai_ingestion_queue_depth`
     near 0, or task signature unchanged);
   - Redis records and Lua scripts are compatible (no renamed keys/fields);
   - external side effects (e-mails, bookings) are acceptable to repeat or not.
2. Pick the last release verified in that environment: `git log --oneline environments/<env>/release.values.yaml`,
   `ls verifications/<env>/`.
3. Actions → *promote* (non-prod) or *promote-production* with that release id and **rollback** ticked; review and merge
   the pull request. Argo CD syncs: PreSync migration (no-op), rollout, smoke test.
4. Active voice calls on the newer voice pods finish during their drain (≤ 30 min); new calls go to the older pods.
5. Never `helm rollback`, `kubectl set image` or `kubectl edit deploy` on Argo CD-managed objects: self-heal reverts
   them, and Git would no longer describe what runs.

**Emergency stop of a bad rollout** (production is down and the pull request route is too slow):
1. Pause the root Application first (its self-heal would switch automated sync back on), then the Application:
   ```bash
   for app in voiceai-production-root voiceai-production; do
     kubectl -n argocd patch application "$app" --type merge -p '{"spec":{"syncPolicy":{"automated":null}}}'
   done
   ```
2. `argocd app rollback voiceai-production <history id>` (Argo CD's own history, not Helm).
3. Immediately open the rollback pull request so that Git matches.
4. Once it is merged, run `bootstrap/apply.sh` of `voice-ai-gitops-prod`: it switches the root's automated sync on
   again, and the root does the same for `voiceai-production`. Record the incident.

## Failure procedures
| Symptom | Check | Fix |
|---|---|---|
| Sync failed in PreSync | `kubectl -n <env> logs job/voiceai-migrations`; Argo CD app events | lock timeout: retry the sync when the blocking query ended; failed migration: fix forward in a new release; migrator secret missing: see "missing secrets" |
| Migration half-applied | `alembic current` from a debug pod: `kubectl -n <env> run mig-debug --rm -it --image=<backend image@digest> --overrides=… -- python -m alembic current` | migrations run in one transaction and roll back; only `CONCURRENTLY` statements can leave an invalid index: drop it (`DROP INDEX CONCURRENTLY`) and re-run |
| `ImagePullBackOff` | `kubectl -n <env> describe pod`: digest/repository | production: the promotion copy failed or ECR expired the image (check `crane digest`); non-prod: the release workflow; node role needs `ecr:*` pull (managed policy) |
| Missing secrets (`CreateContainerConfigError`, ExternalSecret not Ready) | `kubectl -n <env> get externalsecret`; `describe` shows the AWS error | secret not populated (`populate_secrets.py`), key misspelled, ClusterSecretStore role missing (`data-<env>` not applied) |
| `CrashLoopBackOff` | `kubectl logs --previous` | "Refusing to start with insecure production settings" → JWT/INTERNAL token/CORS; DB auth → db-bootstrap not run or rotated password not applied |
| Pending pods | `kubectl describe pod`: insufficient CPU/memory, quota, volume AZ | Cluster Autoscaler log (`kubectl -n kube-system logs deploy/cluster-autoscaler-aws-cluster-autoscaler`), raise node group max, ResourceQuota of the namespace, Alloy volume in another AZ (wait or recreate PVC: queue lost) |
| `OOMKilled` | `kube_pod_container_status_last_terminated_reason` | raise the component's memory limit in the environment values (PR); voice: fewer idle processes |
| API not Ready / health 503 | `/api/health` body: database, redis, realtime | RDS/ElastiCache reachable? security groups, endpoints secret, Multi-AZ failover in progress |
| ALB unhealthy targets | `aws elbv2 describe-target-health`; LBC logs | readiness failing (above); pod readiness gate not injected (namespace label); security group rules created by LBC |
| Celery queue stalled | `voiceai_ingestion_queue_depth` rising, `kubectl logs deploy/voiceai-ingestion` | broker reachable? scale `ingestion.replicas`; a poison document is failed after 2 redeliveries |
| Outbox backlog | `voiceai_outbox_oldest_age_seconds` | dispatcher logs, broker reachability; rows retry with backoff and are marked failed after 10 attempts |
| Voice worker not registering | `kubectl logs deploy/voiceai-voice` (`registered worker`), readiness `/` 503 | LiveKit URL/key/secret per environment; `AGENT_NAME` equal in api and voice; egress 443/UDP allowed (NetworkPolicy) |
| PostgreSQL failover | RDS event "Multi-AZ failover" | automatic (1–2 min); pools reconnect; check outbox and failed ingestions afterwards |
| Redis failover | ElastiCache event | automatic; WebSocket clients reconnect and resync; in-flight handoff deadlines are swept on the next tick; a task may run twice (idempotent) |
| Alloy export failing / queue filling | Alloy logs `Exporting failed`, `otelcol_exporter_queue_size` | Grafana Cloud token (`voiceai/<env>/grafana-cloud`), endpoint; PVC full → raise `alloy.storage.size` (gp3 supports expansion) |
| Alloy persistence lost | pod rescheduled without its volume | data in that queue is gone; the app is unaffected |
| `terraform apply` failed | workflow log; state lock | fix and re-plan (the saved plan is stale); stale lock: `terraform force-unlock`; partial create: the next plan shows the remainder |
| Network policy check | `kubectl -n qa run np-test --rm -it --image=busybox --restart=Never -- wget -T3 -qO- http://voiceai-api.dev:8000/api/health/live` | must time out (only probes from node subnets may reach the probe port; other namespaces' pods may not reach other ports) |

## Pruning in production
Production Applications do not prune automatically. After a release removed a resource, Argo CD shows it as
OutOfSync/orphaned: review it, then `argocd app sync voiceai-production --prune --resource <group>:<kind>:<name>`.

## Disaster recovery
| Scenario | RPO / RTO (targets, not measured) | Procedure |
|---|---|---|
| Bad data written | PITR window (prod 30 d) | restore RDS to a point in time as a new instance, compare, switch `voiceai/<env>/endpoints` (Terraform) after a decision; never in place |
| AZ failure | 0 / minutes | Multi-AZ RDS and ElastiCache fail over; nodes in other AZs take the pods (production keeps NAT per AZ); Alloy may wait for its AZ |
| Region failure | not covered | rebuild from Terraform in another region; restore RDS from a cross-region snapshot copy (enable `copy snapshots` if needed); images re-promoted from non-prod |
| Cluster lost | 0 data (stateless cluster) / ~1–2 h | re-apply foundation + platform, `bootstrap/apply.sh`; Argo CD redeploys from Git; Alloy queues lost |
| Account compromise | — | non-prod cannot write production; rotate every secret (secrets.md), review CloudTrail, re-bootstrap the roles |
| Terraform state lost/corrupted | 0 (versioned bucket) | docs/aws/terraform.md "State recovery" |
S3 documents are versioned (deleted objects recoverable for 30 days). Back up the GitOps repositories like source code.
