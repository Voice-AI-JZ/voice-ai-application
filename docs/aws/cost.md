# Cost considerations

No prices are quoted here: AWS prices change and depend on region, commitments and usage. Use the AWS Pricing
Calculator with the sizes below, and the per-account budget (Terraform `budget` module, e-mail at 80 % actual and
100 % forecast) to watch the real bill.

## Cost-bearing resources
| Resource | Non-prod (default profile) | Production (default profile) | Billed by |
|---|---|---|---|
| EKS control plane | 1 cluster | 1 cluster | hour (extended-support versions cost more: upgrade within standard support) |
| EC2 nodes | 2–6 × m6i/m7i.large | 3–9 × m7i/m6i.xlarge | instance-hour; EBS root volumes |
| NAT gateways | 1 | 1 per AZ (3) | hour + GB processed (image pulls, provider API traffic, telemetry) |
| ALBs | 1 per environment (3) | 1 | hour + LCU |
| RDS | 3 × db.t4g.small/medium, single-AZ, 20–100 GB gp3 | db.m7g.large Multi-AZ, 50–500 GB gp3, 30 d backups | instance-hour, storage, backup storage beyond the free allowance, Performance Insights retention |
| ElastiCache | 3 × single node t4g.micro/small | 2 groups × (primary + replica) m7g.large | node-hour, snapshots |
| EBS (Alloy queues) | 3 × 5 GiB gp3 | 1 × 5 GiB gp3 | GB-month |
| VPC interface endpoints | none | 6 services × 3 AZs | endpoint-hour + GB |
| S3 | documents (+ versions kept 30 d), state | same | GB-month, requests |
| ECR | ≤ 300 images per repository | ≤ 100 | GB-month (non-prod images are the bulk) |
| CloudWatch | control-plane logs (30/365 d), flow logs (REJECT only), Postgres and slow logs, alarms | | GB ingested/stored, alarm-month |
| KMS | one key per environment + state + platform | | key-month + requests |
| Secrets Manager | ~9 secrets per environment + platform | | secret-month + API calls |
| Data transfer | provider APIs (LiveKit/OpenAI/Deepgram/ElevenLabs), Grafana Cloud export, cross-AZ traffic | | GB |
External services (LiveKit, Deepgram, ElevenLabs, OpenAI, Grafana Cloud) are billed by their providers, unchanged.

## Short-lived environments
Everything above except S3/ECR storage is billed per hour while it exists. For a time-boxed run (a demo, a load test),
provision, use and tear down in one go: docs/aws/setup-guide.md sections 11 (teardown, leftover checks) and 12
(provisioning again). What remains between runs (state buckets, their KMS keys, hosted zones) costs little.

## Separate databases and Redis per environment
Dev, QA and staging each have their own RDS instance and ElastiCache node: roughly three times the data-store cost of
one shared instance, in exchange for real isolation (credentials, connection limits, failure blast radius, schema
versions per environment during promotions). Cheaper options that keep isolation:
- smaller classes for dev/qa (`db.t4g.micro`, `cache.t4g.micro`), staging one size up;
- stop dev/qa RDS instances outside working hours (RDS restarts stopped instances after 7 days; automate with
  EventBridge Scheduler) and scale their Deployments to 0 (Argo CD sync windows or values);
- one RDS instance with one *database and role per environment* for dev+qa only — weaker isolation (shared instance
  limits and maintenance), never for staging/production; requires changing `app-environment` to accept an existing
  instance (not implemented).
- interface endpoints off in non-prod (default), one NAT gateway in non-prod (default; AZ-failure trade-off below).

## Availability trade-offs of the non-prod profile
One NAT gateway: if its AZ fails, pods in the other AZs lose internet egress (provider APIs, image pulls) until it
returns. Single-AZ RDS and single-node ElastiCache: an instance failure means minutes of downtime and, for Redis, loss of
transient state (presence, deadlines, queued tasks — recovered by the outbox/reaper mechanisms). Acceptable for dev/qa;
staging is the place to rehearse failovers if you size it like production.
