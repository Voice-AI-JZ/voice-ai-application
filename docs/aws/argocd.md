# Argo CD: bootstrap, access, GitOps repository setup

## Installation (Terraform, platform layer)
`voice-ai-infrastructure/modules/eks-platform` installs the `argo/argo-cd` chart 10.20.12 (Argo CD v3.6) into `argocd`:
ClusterIP only, server-side diff, no Dex (no SSO yet), RBAC default "no access", Notifications with the GitHub commit
status templates (`argocd-values.yaml`), production with two replicas and redis-ha. Repository and notification
credentials are synced by External Secrets from `voiceai/platform/argocd-repository` and `…-notifications`
(GitHub Apps; see docs/aws/github.md) — no credentials are typed into Argo CD.

## Private access
The UI/API is never exposed (no Ingress, no LoadBalancer). From your workstation:
```bash
aws ssm start-session --target <admin_host_instance_id> \
  --document-name AWS-StartPortForwardingSessionToRemoteHost \
  --parameters '{"host":["<EKS API endpoint host>"],"portNumber":["443"],"localPortNumber":["8443"]}'
# or log in to the admin host and port-forward there:
kubectl -n argocd port-forward svc/argo-cd-argocd-server 8080:443
kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d   # once
```
Change the initial password, then configure SSO (OIDC through your identity provider: `configs.cm.oidc.config`)
mapping groups to `voiceai:argocd-admins` / `voiceai:viewers`, and set `admin.enabled: "false"`. In production, only the
platform team gets the admin group; deployments happen through Git, so nobody needs write access in the UI.

## Bootstrap: one root Application per cluster (App of Apps)
```bash
# on the admin host, kubectl context of the cluster; once per cluster, and whenever a bootstrap/*.yaml file changes
git clone https://github.com/<owner>/voice-ai-gitops-nonprod.git && cd voice-ai-gitops-nonprod
bootstrap/apply.sh
```
It shows a server-side diff, asks for confirmation and applies the AppProjects, the locked `default` project and the
root Application. The root then creates the environment Applications from `bootstrap/applications/` on `main`:

| | non-prod cluster | production cluster |
|---|---|---|
| Root Application (and its AppProject) | `voiceai-nonprod-root` | `voiceai-production-root` |
| Applications it creates and updates | `voiceai-dev`, `voiceai-qa`, `voiceai-staging` | `voiceai-production` |
| AppProject of those Applications | `voiceai-nonprod` | `voiceai-production` |

- **Changing an Application** (sync policy, ignored fields): edit `bootstrap/applications/voiceai-<env>.yaml` in a pull
  request. The root applies it after the merge, without an administrator. Manual edits of an Application in the cluster
  are reverted, including a paused sync policy ([runbooks.md](runbooks.md), emergency stop).
- **Removing an Application**: the root never prunes. After its file is gone the Application keeps running and the root
  shows OutOfSync until an administrator deletes it.
- **Limits**: the root's project allows only `Application` objects in `argocd`. The AppProjects and the root itself are
  not synced from Git, so changing which repositories, namespaces and kinds Argo CD may deploy requires cluster-admin,
  not repository write access. The `validate` check rejects anything else in `bootstrap/applications/`.
- **Health**: the root is Healthy even when an environment is not; look at each Application.
- **Repository URL**: Argo CD reads it from the manifests. Under another owner than `Voice-AI-JZ`, replace it first
  ([setup-guide.md](setup-guide.md) 4.2).

## GitOps repository setup
1. Create the repository on GitHub, push the local `voice-ai-gitops-nonprod` (or `voice-ai-gitops-prod`), protect
   `main` ([github.md](github.md)); `CODEOWNERS` names the repository owner.
2. Fill `environments/<env>/values.yaml` from `terraform output helm_values` of `data-<env>`; the first release creates
   `chart/` and `release.values.yaml`. Until then the Application reports that the path does not exist — expected.
3. Install the GitHub Apps (Argo CD read + statuses; release bot) and populate the platform secrets.

## Sync behaviour
| | non-prod | production |
|---|---|---|
| Automated sync | yes (`main`) | yes (`main`, which changes only through reviewed PRs) |
| Self-heal | yes | yes |
| Prune | yes, last (`PruneLast`) | **no** — operator prunes after review |
| Retry | 3× with backoff | same |
| Ignored fields | `voiceai-api` `/spec/replicas` (HPA) | same |
Hooks: PreSync wave −10 (migrations ServiceAccount, ExternalSecret and egress NetworkPolicy), PreSync wave 0 (migration
Job), PostSync smoke Job; hook objects are replaced at the next sync (`BeforeHookCreation`), so the last run's logs stay
inspectable.
Never use `helm rollback`/`helm upgrade` on these releases: Argo CD renders the chart itself and records its own
history (`argocd app history`); rollbacks are GitOps changes (docs/aws/runbooks.md).
