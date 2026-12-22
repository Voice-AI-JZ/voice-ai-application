# Setup guide: from empty AWS accounts to dev → qa → staging → production, then teardown

This is the complete, ordered checklist for running the system (four repositories, section 4.1) on real AWS for a
limited time and removing it again afterwards. It links to the reference documents in this folder instead of repeating them. Nothing has been run against AWS yet: this is also the first real
test of the Terraform, the chart and the workflows. Expect to fix small things on the way; section 13 lists the likely
ones.

Each command block says where it runs:
**[laptop]** = WSL Ubuntu on your computer, **[admin host]** / **[runner host]** = an SSM shell on that EC2
instance, **[browser]** = a web console.

Placeholders used throughout (write your values down in a private note, not in a repository):

| Placeholder | Meaning | Example |
|---|---|---|
| `<owner>` | the GitHub organisation that owns all four repositories, with its exact capitalisation (AWS compares it case-sensitively, 5.1) | `Voice-AI-JZ` |
| `<nonprod-id>` / `<prod-id>` | 12-digit AWS account ids | `111111111111` |
| `<region>` | AWS region | `ap-southeast-2` (every default in the code assumes it) |
| `<prod-zone>` | public DNS zone in the production account | `example.com` or `voiceai.example.com` |
| `<nonprod-zone>` | public DNS zone in the non-prod account | `nonprod.<prod-zone>` |
| `<alerts-email>` | address for budget/alarm mails | a dedicated alias (it appears in public workflow logs, see 0.3) |
| `<prefix>` | short prefix for GitHub App names (globally unique, max. 34 characters per name) | `jd` |

Repository names: `voice-ai-application`, `voice-ai-infrastructure`, `voice-ai-gitops-nonprod`, `voice-ai-gitops-prod`
(section 4.1). Releases are built from `main` of `voice-ai-application` once the repository variable `RELEASE_ENABLED` is set
(section 7.6).

---

## 0. Before you start

### 0.1 What you will have
Two AWS accounts in one AWS Organization. Non-prod: one private EKS cluster with the namespaces dev, qa and staging,
one RDS PostgreSQL, ElastiCache, S3 bucket and set of secrets per environment, ECR. Production: its own VPC, private
EKS cluster, Multi-AZ RDS, ElastiCache with replica plus a separate Celery broker, S3, secrets, ECR. Argo CD in each
cluster, four GitHub repositories, GitHub Actions with OIDC (no AWS keys anywhere). Architecture:
[README.md](README.md); roles: [accounts-and-iam.md](accounts-and-iam.md).

### 0.2 Time and cost
- Calendar time: plan a preparation day (accounts, quota requests, domain, GitHub Apps; quota increases can take
  hours or longer), a day for non-prod, a day for production and the end-to-end check, then the teardown (1–2 hours).
- Cost: almost everything is billed per hour while it exists (two EKS control planes, NAT gateways — 1 non-prod,
  3 production —, EC2 nodes and hosts, 4 RDS instances of which one Multi-AZ, ElastiCache nodes, 4 ALBs, production
  VPC interface endpoints). The bill is roughly "hourly rate × hours it existed", so tear down as soon as you no longer
  need it. Estimate with the [AWS Pricing Calculator](https://calculator.aws/) using the sizes in [cost.md](cost.md).
  Terraform creates a budget per account that e-mails `<alerts-email>` at 80 % of the monthly amount
  (`monthly_budget_usd`, defaults 1500 non-prod / 3000 production — lower them in `TF_VARS` if you like).
- Paid third parties: LiveKit Cloud, OpenAI, Deepgram, ElevenLabs (per call), Grafana Cloud (free tier is enough),
  a domain name (yearly).

### 0.3 Decision: repository visibility (recommendation: all public)
| | All repositories **public** (GitHub Free) — recommended | Infrastructure repository **private** |
|---|---|---|
| Environment approvals (required reviewers) for Terraform apply and production promotion | available | **not available** on Free, Pro or Team for private repositories ([GitHub docs](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments)); Pro/Team give environment secrets/variables and branch rules only |
| Branch rulesets | available | needs GitHub Pro or higher |
| Self-hosted runner (needed for the `platform` layer: the EKS API is private) | GitHub warns that self-hosted runners "should almost never be used for public repositories" because a fork pull request could run code on it. Mitigations below | safe |
| Workflow logs and Terraform plans | **public**: account ids, hostnames, role ARNs and the alert e-mail addresses are visible (no secret values: Terraform never sees them) | private |

Mitigations when the infrastructure repository is public (all are part of this guide):
1. Settings → Actions → General → *Approval for running fork pull request workflows from contributors* →
   **Require approval for all external contributors**, and never approve a fork pull request run.
2. The runner has a single custom label per account (`voiceai-vpc-nonprod` / `voiceai-vpc-production`), only
   `terraform-deploy` asks for it, and pull-request workflows never use it.
3. The runner instance's own IAM role allows only SSM. AWS credentials come only from OIDC roles bound to named
   environments, and the environments of the apply roles accept runs from `main` only.
4. **Stop the runner service when no platform run is happening** (section 6.4) and destroy it in the teardown.
5. Use an alert address you do not mind being public.

The GitOps repositories contain no secrets and no self-hosted runner, so public is fine for them. The application
repository is already public.

### 0.4 Laptop tools (Windows → WSL)
1. Install WSL with Ubuntu: <https://learn.microsoft.com/windows/wsl/install> (`wsl --install -d Ubuntu` in an
   administrator PowerShell, reboot, create the Linux user).
2. **[laptop]** in Ubuntu:
   ```bash
   sudo apt-get update && sudo apt-get install -y git jq unzip openssl curl dnsutils python3-boto3   # python3-boto3: scripts/populate_secrets.py
   ```
3. AWS CLI v2: <https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html> (Linux x86_64 steps).
4. Session Manager plugin (for port forwarding to Argo CD):
   <https://docs.aws.amazon.com/systems-manager/latest/userguide/install-plugin-debian-and-ubuntu.html>.
5. Terraform **1.17.3** (the version CI uses): download `terraform_1.17.3_linux_amd64.zip` from
   <https://releases.hashicorp.com/terraform/1.17.3/>, check it against `terraform_1.17.3_SHA256SUMS` from the same
   page, `sudo unzip terraform_1.17.3_linux_amd64.zip -d /usr/local/bin`.
6. Optional: GitHub CLI <https://cli.github.com/> (`gh auth login`).

Keep secret files only in `~/secure` inside WSL (`mkdir -m 700 ~/secure`), never inside a repository clone.

---

## 1. AWS accounts

### 1.1 Management account
1. **[browser]** Sign in to (or create) the account that will own the organisation:
   <https://signin.aws.amazon.com/signup?request_type=register>. This account will only hold the organisation,
   IAM Identity Center and billing — no workloads.
2. If it is on the AWS *free account plan*, upgrade it: <https://console.aws.amazon.com/billing/home?#/freetier/upgrade>
   (free-plan accounts upgrade automatically when they join an organisation; the plan limits services).
3. Root user MFA: <https://console.aws.amazon.com/iam/home#/security_credentials> → *Assign MFA device*.
4. Optional but useful: enable Cost Explorer <https://console.aws.amazon.com/cost-management/home#/cost-explorer> and
   create an organisation-wide budget <https://console.aws.amazon.com/billing/home#/budgets> (e.g. a daily cost budget)
   — the Terraform budgets only cover their own account.

### 1.2 Organization and the two workload accounts
1. **[browser]** <https://console.aws.amazon.com/organizations/v2/home> → *Create an organization*.
2. *Add an AWS account* → *Create an AWS account* (<https://console.aws.amazon.com/organizations/v2/home/accounts/add/create>):
   - name `voiceai-nonprod`, a unique e-mail (plus addressing works, e.g. `you+voiceai-nonprod@…`), IAM role name
     left at `OrganizationAccountAccessRole`;
   - again with `voiceai-production`.
3. Note both account ids (`<nonprod-id>`, `<prod-id>`) from the account list.
4. Check that the organisation allows `<region>`: <https://console.aws.amazon.com/organizations/v2/home/policies/service-control-policy>.
   An organisation can carry a service control policy that denies every Region outside a fixed list (for example
   `AdvancedModeRegionRestrictionSecurityControlPolicy`, attached to the root). Either use an allowed Region as
   `<region>` (variable `aws_region`, `availability_zones`, `AWS_REGION` of the GitHub environments, `aws.region` of
   the chart) or have the policy changed by whoever owns it. Such a denial reads *explicit deny in a service control
   policy* and is not fixed by IAM permissions.

### 1.3 IAM Identity Center (your daily login, no IAM users)
An organisation with a single administrator can skip Identity Center: sign in to the management account with
`aws login` and let the two profiles below assume `OrganizationAccountAccessRole` (`role_arn`, `source_profile`). Its
ARN, `arn:aws:iam::<account-id>:role/OrganizationAccountAccessRole`, then takes the place of the Identity Center
administrator role ARN everywhere in this guide, and `aws login` the place of `aws sso login`.

1. **[browser]** <https://console.aws.amazon.com/singlesignon/home?region=ap-southeast-2> → *Enable* (organisation
   instance, in `<region>`).
2. *Users* → *Add user* (you) → accept the invitation e-mail, set a password and MFA.
3. *Permission sets* → *Create permission set* → *Predefined* → `AdministratorAccess` (session duration e.g. 8 h).
4. *AWS accounts* → select `voiceai-nonprod` and `voiceai-production` → *Assign users or groups* → you →
   `AdministratorAccess`.
5. *Settings* → copy the *AWS access portal URL*.
6. **[laptop]** create two CLI profiles (<https://docs.aws.amazon.com/cli/latest/userguide/sso-configure-profile-token.html>):
   ```bash
   aws configure sso --profile voiceai-nonprod-admin      # start URL = access portal URL, region <region>, pick voiceai-nonprod
   aws configure sso --profile voiceai-production-admin   # pick voiceai-production
   aws sso login --profile voiceai-nonprod-admin
   aws sts get-caller-identity --profile voiceai-nonprod-admin
   aws sts get-caller-identity --profile voiceai-production-admin
   ```
7. Note the Identity Center administrator role ARN of each account (it gets cluster-admin in EKS so the EKS console
   can show Kubernetes objects; copy it exactly, including its path):
   ```bash
   for p in voiceai-nonprod-admin voiceai-production-admin; do
     aws iam list-roles --profile $p --path-prefix /aws-reserved/sso.amazonaws.com/ \
       --query 'Roles[?starts_with(RoleName, `AWSReservedSSO_AdministratorAccess`)].Arn' --output text
   done
   ```

### 1.4 Service quotas (do this on day one)
New accounts start with low EC2 limits (the default of *Running On-Demand Standard (A, C, D, H, I, M, R, T, Z)
instances* is 5 vCPUs). The default profiles need up to 6 × m6i/m7i.large (non-prod) and 9 × m7i/m6i.xlarge
(production) nodes plus two t3.small hosts per account.

**[browser]** sign in to each workload account from the access portal, region `<region>`:
- <https://console.aws.amazon.com/servicequotas/home/services/ec2/quotas/L-1216C47A> → *Request increase at account
  level*: non-prod **32**, production **64** vCPUs.
- Check <https://console.aws.amazon.com/servicequotas/home/services/ec2/quotas/L-0263D0A3> (EC2-VPC Elastic IPs,
  default 5): production needs 3 (one per NAT gateway), non-prod 1.

The node groups start with 10 (non-prod) and 16 (production) vCPUs including the two hosts, so the foundation layers can
be applied once the current quota covers that; scaling out to the maximum needs the full increases.

---

## 2. Domain and DNS zones
The ACM certificates are validated and the public records are created by Terraform in the zone of the same account,
so each account gets its own hosted zone (a hosted zone costs a small monthly fee and survives the teardown).

1. **Domain**: either register one in the production account (**[browser]**
   <https://console.aws.amazon.com/route53/domains/home> → *Register domains*; Route 53 creates its hosted zone, which
   becomes `<prod-zone>`), or use a domain you own elsewhere: create a hosted zone for a subdomain such as
   `voiceai.example.com` in the production account (<https://console.aws.amazon.com/route53/v2/hostedzones> →
   *Create hosted zone*, public) and add an `NS` record for `voiceai` with its four name servers at your registrar.
2. **Non-prod zone**: in the non-prod account create the public hosted zone `<nonprod-zone>` (e.g.
   `nonprod.example.com`). Copy its four name servers. In the production zone create a record named `nonprod`, type
   `NS`, value = those four servers (delegation).
3. **[laptop]** check: `dig +short NS <nonprod-zone>` shows the non-prod name servers.
4. Note both hosted zone ids (`Z…`). Host names used below: `dev.<nonprod-zone>`, `qa.<nonprod-zone>`,
   `staging.<nonprod-zone>`, and `app.<prod-zone>` for production (any names inside the zones work).

---

## 3. External services and the secret files
| Service | What to create | Where |
|---|---|---|
| LiveKit Cloud | **four projects**: `voiceai-dev`, `voiceai-qa`, `voiceai-staging`, `voiceai-production` (free projects share one allowance). Per project: the project URL `wss://….livekit.cloud`, and an API key + secret (project *Settings* → keys). The webhook is added later (7.9) | <https://cloud.livekit.io> |
| OpenAI | one API key per environment (a separate project per environment is cleanest) | <https://platform.openai.com/api-keys> |
| Deepgram | one API key per environment | <https://console.deepgram.com> |
| ElevenLabs | one API key per environment (developer settings → API keys) | <https://elevenlabs.io/app> |
| Grafana Cloud | one stack; *OpenTelemetry* tile → *Configure*: OTLP endpoint, instance id, and a token with metrics/logs/traces write | <https://grafana.com/auth/sign-up/create-user>, then <https://grafana.com/profile/org> |

**[laptop]** all these values go into **one file that stays on your workstation**, a copy of the reference file
[`voice-ai-infrastructure/scripts/secrets.example.toml`](https://github.com/Voice-AI-JZ/voice-ai-infrastructure/blob/main/scripts/secrets.example.toml)
(every secret ID and key of both accounts, with comments on where each value comes from). Once the repositories are
cloned (4.2):
```bash
mkdir -m 700 -p ~/secure
install -m 600 ~/Voice-AI/voice-ai-infrastructure/scripts/secrets.example.toml ~/secure/voiceai-secrets.toml
nano ~/secure/voiceai-secrets.toml     # fill what you have; "" = leave as it is
```
`scripts/populate_secrets.py` writes the file's values into Secrets Manager (6.5, 7.2, 8, 9.4, 9.5). Empty values
are skipped, so fill in what you have now and the rest later. Inventory and rotation: [secrets.md](secrets.md).

---

## 4. GitHub

### 4.1 The organisation and the four repositories
| Repository | Contents |
|---|---|
| `voice-ai-application` | backend, frontend, Dockerfiles, Helm chart, `ci.yaml` and `release.yaml`, this documentation |
| `voice-ai-infrastructure` | Terraform (`modules/`, `live/<account>/<layer>`), operator scripts, `terraform-checks` and `terraform-deploy` |
| `voice-ai-gitops-nonprod` | release records and values of dev, qa and staging; `validate`, `promote`, `deployment-status` |
| `voice-ai-gitops-prod` | the same for production; `validate`, `promote-production`, `deployment-status` |

All four belong to one GitHub organisation (`<owner>`): the workflows address the other repositories through the
owner of the repository they run in, and the GitHub Apps (4.4) are installed on that organisation. Locally they sit
side by side in one `Voice-AI` folder, each its own Git repository with its own history.

**[browser]** organisation settings (once):
1. `https://github.com/organizations/<owner>/settings/security` → **Require two-factor authentication** for everyone
   in the organisation.
2. `https://github.com/organizations/<owner>/settings/actions` → *Approval for running fork pull request workflows from
   contributors*: **Require approval for all external contributors**; *Workflow permissions*: **Read repository
   contents and packages permissions**, *Allow GitHub Actions to create and approve pull requests* unticked. New
   repositories inherit this (4.3 checks it per repository).
3. Teams for `CODEOWNERS`: `https://github.com/orgs/<owner>/new-team` twice — `voiceai-platform` and
   `voiceai-release-managers`, visibility **Visible** (GitHub ignores secret teams in `CODEOWNERS`); add yourself to
   both. They get repository access in 4.2.

**[browser]** the application repository, if it exists under another account (for example your personal one):
- **transfer** it: `https://github.com/<user>/<name>/settings` → *Danger Zone* → **Transfer ownership** → `<owner>`;
  then *General* → *Repository name* → `voice-ai-application`. GitHub redirects the old URLs. Integrations installed on the
  old account (deployment platforms, for example) lose access until they are granted access to the organisation; or
- leave it there and create an empty `voice-ai-application` in the organisation together with the other three (4.2).

Either way, point your clone at the organisation:
`git -C voice-ai-application remote set-url origin https://github.com/<owner>/voice-ai-application.git`. (If you choose another name,
use it wherever this guide says `voice-ai-application`, including `application_repository` in 5.2.)

### 4.2 Create the repositories in the organisation and push them
**[browser]** `https://github.com/organizations/<owner>/repositories/new` for each repository that does not exist yet —
`voice-ai-infrastructure`, `voice-ai-gitops-nonprod`, `voice-ai-gitops-prod` (and `voice-ai-application` if you did not
transfer it) — **Public** (0.3), no README/licence/.gitignore. Then each repository → *Settings* → *Collaborators and
teams* → *Add teams*: `voiceai-platform` with **Write** on all four, `voiceai-release-managers` with **Write** on
`voice-ai-gitops-prod` (`CODEOWNERS` ignores teams without write access). Then, in the `Voice-AI` folder (Git Bash or
the VS Code terminal):
```bash
for r in voice-ai-infrastructure voice-ai-gitops-nonprod voice-ai-gitops-prod; do
  git -C "$r" remote get-url origin >/dev/null 2>&1 || git -C "$r" remote add origin "https://github.com/<owner>/$r.git"
  git -C "$r" push -u origin main
done
git -C voice-ai-application push -u origin main    # only if voice-ai-application is a new, empty repository
```
Under another owner than `Voice-AI-JZ`, first put your repository URLs into the Argo CD manifests and commit them in both
GitOps repositories (Argo CD reads them from Git; the `validate` check fails until they match):
`sed -i 's#github.com/Voice-AI-JZ/#github.com/<owner>/#' voice-ai-gitops-*/bootstrap/{,applications/}*.yaml`.

The first pushes run each repository's checks on GitHub (CI, `terraform-checks` static checks, `validate`); none of
them needs AWS. The release workflow runs CI only until `RELEASE_ENABLED` is set (7.6).

**[laptop]** a working copy in WSL for the commands of this guide, with the same layout:
```bash
mkdir -p ~/Voice-AI && cd ~/Voice-AI
for r in voice-ai-application voice-ai-infrastructure voice-ai-gitops-nonprod voice-ai-gitops-prod; do
  git clone "https://github.com/<owner>/$r.git"
done
```

### 4.3 Actions settings (all four repositories, including the application repository)
**[browser]** `https://github.com/<owner>/<repo>/settings/actions`:
- *Approval for running fork pull request workflows from contributors*: **Require approval for all external contributors**.
- *Workflow permissions*: **Read repository contents and packages permissions**; leave *Allow GitHub Actions to create
  and approve pull requests* **unticked** (the bots below open pull requests, not `GITHUB_TOKEN`).

### 4.4 GitHub Apps (cross-repository automation)
**[browser]** `https://github.com/organizations/<owner>/settings/apps/new` (Apps owned by the organisation), four
times. For each: a name (globally unique, ≤ 34 characters), *Homepage URL* `https://github.com/<owner>`, *Webhook* →
untick **Active**, *Where can this GitHub App be installed?* → **Only on this account** (= the organisation), and these
*Repository permissions* (everything else: no access):

| App name | Contents | Pull requests | Commit statuses | Install on |
|---|---|---|---|---|
| `<prefix>-voiceai-gitops-bot` | Read and write | Read and write | Read-only | `voice-ai-gitops-nonprod` |
| `<prefix>-voiceai-prod-bot` | Read and write | Read and write | Read-only | `voice-ai-gitops-prod` **and** `voice-ai-gitops-nonprod` (it reads the staging evidence) |
| `<prefix>-voiceai-argocd-np` | Read-only | – | Read and write | `voice-ai-gitops-nonprod` |
| `<prefix>-voiceai-argocd-prod` | Read-only | – | Read and write | `voice-ai-gitops-prod` |

After *Create GitHub App*: note the **App ID** (top of the App's page), *Private keys* → **Generate a private key**
(a `.pem` downloads — move it to `~/secure/`), then *Install App* → the organisation → **Only select repositories** →
the repositories in the table. The **installation id** is the number at the end of the URL
`https://github.com/organizations/<owner>/settings/installations/<installation id>` (open it via
`https://github.com/organizations/<owner>/settings/installations` → *Configure*). Roles of each App:
[github.md](github.md).

**[laptop]** in `~/secure/voiceai-secrets.toml` (section 3): the `argocd-np` App's id, installation id and key under
`[nonprod."voiceai/platform/argocd-repository"]` **and** `…argocd-notifications"]` (the same App, the same three
values), the `argocd-prod` App's under the `[production…]` tables. For the key, `GITHUB_APP_PRIVATE_KEY_FILE =
"<argocd-np>.pem"` (path relative to `~/secure`) saves pasting it. `chmod 600 ~/secure/*`.

### 4.5 Branch rulesets
**[browser]** `https://github.com/<owner>/<repo>/settings/rules` → *New ruleset* → *New branch ruleset*, enforcement
**Active**, target **Include default branch**, rules **Restrict deletions**, **Block force pushes**, and:

| Repository | Require a pull request | Required status checks | Bypass list |
|---|---|---|---|
| `voice-ai-gitops-nonprod` | 1 approval, *Require review from Code Owners* | `validate` | the App `<prefix>-voiceai-gitops-bot` (mode *Always*: dev releases push to `main` directly); *Repository admin* (mode *For pull requests only*) |
| `voice-ai-gitops-prod` | 1 approval, *Require review from Code Owners*; also **Require linear history** | `validate` | *Repository admin*, mode **For pull requests only** — nobody else, never *Always* |
| `voice-ai-infrastructure` | 0 approvals (you are the only author: you cannot approve your own pull requests) | `fmt, validate, tflint, checkov, shellcheck` | none |
| `voice-ai-application` | 0 approvals | `backend lint + tests`, `frontend typecheck + tests + build`, `Playwright end-to-end`, `Helm chart, workflows, scripts`, `images build + vulnerability, secret and config scans` | none |

Status checks are selected by the job's display name (shown above). Promotion pull requests are opened by the bot
Apps, so you approve them as the code owner like a release manager would. Your own pull requests (environment values,
the teardown change) cannot be approved by yourself: GitHub does not let an author approve their own pull request.
The *For pull requests only* bypass lets you merge them with an explicit, logged "bypass rules" merge while direct
pushes stay blocked. With a second person, remove that bypass and let them approve. A status check can be selected in a ruleset only after it has run
once; add the checks after the first pull request (4.5 can be finished later).

---

## 5. Bootstrap both accounts (state bucket, Terraform roles, GitHub OIDC)
Details: [terraform.md](terraform.md).

### 5.1 Non-prod and production
**[laptop]**
```bash
cd ~/Voice-AI/voice-ai-infrastructure
cp live/nonprod/bootstrap/terraform.tfvars.example live/nonprod/bootstrap/terraform.tfvars
cp live/production/bootstrap/terraform.tfvars.example live/production/bootstrap/terraform.tfvars
# edit both: aws_account_id, and github_owner / infrastructure_repository in the form GitHub puts into its tokens:
gh api repos/<owner>/voice-ai-infrastructure/actions/oidc/customization/sub -q .sub_claim_prefix
#   repo:<owner>@<owner-id>/voice-ai-infrastructure@<repo-id>
#   -> github_owner = "<owner>@<owner-id>", infrastructure_repository = "voice-ai-infrastructure@<repo-id>"
# The role trust policies compare this subject exactly, capitals included. Without ids in the prefix, use plain names.

aws sso login --profile voiceai-nonprod-admin
AWS_PROFILE=voiceai-nonprod-admin scripts/bootstrap-account.sh nonprod <nonprod-id>
AWS_PROFILE=voiceai-nonprod-admin terraform -chdir=live/nonprod/bootstrap output

aws sso login --profile voiceai-production-admin
AWS_PROFILE=voiceai-production-admin scripts/bootstrap-account.sh production <prod-id>
AWS_PROFILE=voiceai-production-admin terraform -chdir=live/production/bootstrap output
openssl rand -hex 32   # TF_PLAN_ENCRYPTION_KEY for non-prod
openssl rand -hex 32   # TF_PLAN_ENCRYPTION_KEY for production (a different value)
```
Note per account: `state_bucket`, `terraform_plan_role_arn`, `terraform_apply_role_arn`. The script leaves
`live/<account>/backend.hcl` (git-ignored) in your clone; you use it to read outputs of later layers.

### 5.2 Environments of `voice-ai-infrastructure`
**[browser]** `https://github.com/<owner>/voice-ai-infrastructure/settings/environments` → *New environment*:

| Environment | Deployment branches | Required reviewers | Variables | Secret |
|---|---|---|---|---|
| `nonprod-plan` | No restriction (pull-request plans run from PR refs) | – | `AWS_ACCOUNT_ID`=`<nonprod-id>`, `AWS_REGION`=`<region>`, `TF_ROLE_ARN`=non-prod **plan** role, `TF_STATE_BUCKET`, `TF_VARS` (below) | `TF_PLAN_ENCRYPTION_KEY` |
| `nonprod-apply` | Selected: `main` | you | `AWS_ACCOUNT_ID`, `AWS_REGION`, `TF_ROLE_ARN`=non-prod **apply** role, `TF_STATE_BUCKET` | same key |
| `production-plan` | Selected: `main` | you | production values, **plan** role, `TF_VARS` (below) | production key |
| `production-apply` | Selected: `main` | you | production values, **apply** role | production key |

Leave *Prevent self-review* unticked (you start the runs and approve them). `TF_VARS` is read only by the plan
jobs. Non-prod `TF_VARS` (JSON; layers you have not reached yet may stay in it — each run reads only its own layer):
```json
{
  "foundation": {
    "aws_account_id": "<nonprod-id>",
    "github_owner": "<owner>@<owner-id>",
    "application_repository": "voice-ai-application@<repo-id>",
    "gitops_repository": "voice-ai-gitops-nonprod@<repo-id>",
    "budget_alert_emails": ["<alerts-email>"],
    "break_glass_admin_role_arns": ["<non-prod Identity Center admin role ARN from 1.3>"]
  },
  "platform": {
    "aws_account_id": "<nonprod-id>",
    "state_bucket": "voiceai-nonprod-tfstate-<nonprod-id>",
    "gitops_repository_url": "https://github.com/<owner>/voice-ai-gitops-nonprod.git"
  },
  "data-dev": {
    "aws_account_id": "<nonprod-id>",
    "state_bucket": "voiceai-nonprod-tfstate-<nonprod-id>",
    "public_host": "dev.<nonprod-zone>",
    "smoke_account_email": "smoke+dev@<nonprod-zone>",
    "alarm_emails": ["<alerts-email>"],
    "route53_zone_id": "<non-prod zone id>",
    "create_dns_record": false
  },
  "data-qa": {
    "aws_account_id": "<nonprod-id>",
    "state_bucket": "voiceai-nonprod-tfstate-<nonprod-id>",
    "public_host": "qa.<nonprod-zone>",
    "smoke_account_email": "smoke+qa@<nonprod-zone>",
    "alarm_emails": ["<alerts-email>"],
    "route53_zone_id": "<non-prod zone id>",
    "create_dns_record": false
  },
  "data-staging": {
    "aws_account_id": "<nonprod-id>",
    "state_bucket": "voiceai-nonprod-tfstate-<nonprod-id>",
    "public_host": "staging.<nonprod-zone>",
    "smoke_account_email": "smoke+staging@<nonprod-zone>",
    "alarm_emails": ["<alerts-email>"],
    "route53_zone_id": "<non-prod zone id>",
    "create_dns_record": false
  }
}
```
Production `TF_VARS`:
```json
{
  "foundation": {
    "aws_account_id": "<prod-id>",
    "github_owner": "<owner>@<owner-id>",
    "gitops_repository": "voice-ai-gitops-prod@<repo-id>",
    "budget_alert_emails": ["<alerts-email>"],
    "nonprod_ecr_repository_arns": [
      "arn:aws:ecr:<region>:<nonprod-id>:repository/voiceai/backend",
      "arn:aws:ecr:<region>:<nonprod-id>:repository/voiceai/frontend"
    ],
    "break_glass_admin_role_arns": ["<production Identity Center admin role ARN>"]
  },
  "platform": {
    "aws_account_id": "<prod-id>",
    "state_bucket": "voiceai-production-tfstate-<prod-id>",
    "gitops_repository_url": "https://github.com/<owner>/voice-ai-gitops-prod.git"
  },
  "data-production": {
    "aws_account_id": "<prod-id>",
    "state_bucket": "voiceai-production-tfstate-<prod-id>",
    "public_host": "app.<prod-zone>",
    "smoke_account_email": "smoke+production@<prod-zone>",
    "alarm_emails": ["<alerts-email>"],
    "route53_zone_id": "<production zone id>",
    "create_dns_record": false
  }
}
```
The ids of `github_owner` and the repository names come from the `sub_claim_prefix` of each repository (5.1).
The `smoke_account_email` is only a login name of the synthetic monitoring account; it does not need a mailbox.
Every variable and its default: `live/<account>/<layer>/variables.tf`.

### 5.3 How to run a layer
**[browser]** `https://github.com/<owner>/voice-ai-infrastructure/actions/workflows/terraform-deploy.yaml` → *Run
workflow* → branch `main`, account, layer, operation `apply` → the *plan* job posts the plan in the run summary →
read it → *Review deployments* → approve `<account>-apply` → the *apply* job applies exactly that plan (it refuses a
plan older than two hours or made from another commit).

**[laptop]** reading the outputs of a layer:
```bash
cd ~/Voice-AI/voice-ai-infrastructure && git pull
AWS_PROFILE=voiceai-nonprod-admin terraform -chdir=live/nonprod/<layer> init -backend-config=../backend.hcl -reconfigure
AWS_PROFILE=voiceai-nonprod-admin terraform -chdir=live/nonprod/<layer> output
```

---

## 6. Non-prod foundation, runner and platform

### 6.1 Foundation
Run `nonprod` / `foundation` / `apply` (5.3). It creates the VPC, EKS, node group, ECR, the CI roles, the admin host
and the runner host; expect several tens of minutes. Then read its outputs (5.3): `cluster_name`,
`admin_host_instance_id`, `ci_runner_instance_id`, `ecr_repository_urls`, `ecr_repository_arns`, `ci_role_arns`.

### 6.2 Register the non-prod runner
1. **[browser]** runner version and checksum: <https://github.com/actions/runner/releases> → latest release → the
   SHA-256 of `actions-runner-linux-x64-<version>.tar.gz` from the release notes.
2. **[browser]** registration token (valid one hour):
   `https://github.com/<owner>/voice-ai-infrastructure/settings/actions/runners/new?arch=x64&os=linux` → copy the value
   after `--token` (do not run GitHub's commands).
3. **[laptop]** `aws ssm start-session --profile voiceai-nonprod-admin --region <region> --target <ci_runner_instance_id>`
   (or **[browser]** EC2 → Instances → the runner → *Connect* → *Session Manager*).
4. **[runner host]**
   ```bash
   sudo -i
   git clone https://github.com/<owner>/voice-ai-infrastructure.git /root/infra
   bash /root/infra/scripts/runner-setup.sh nonprod <owner>/voice-ai-infrastructure <version> <sha256>   # paste the token
   ```
5. **[browser]** `https://github.com/<owner>/voice-ai-infrastructure/settings/actions/runners` shows the runner
   **Idle** with the label `voiceai-vpc-nonprod`.

### 6.3 Platform
Run `nonprod` / `platform` / `apply`. It runs on your runner and installs the AWS Load Balancer Controller, External
Secrets, EBS CSI, metrics-server, Cluster Autoscaler, Alloy (cluster metrics), Argo CD and the namespaces.

### 6.4 Stop the runner between platform runs (public repository)
**[runner host]** `cd /home/runner/actions-runner && sudo ./svc.sh stop` — and `sudo ./svc.sh start` before the next
platform run (teardown included). A stopped runner shows *Offline*; platform jobs wait in the queue until it is started.

### 6.5 Platform secrets
**[laptop]** (after the platform layer created the secrets; `account_id` in the `[nonprod]` table = `<nonprod-id>`):
```bash
cd ~/Voice-AI/voice-ai-infrastructure
aws sso login --profile voiceai-nonprod-admin
python3 scripts/populate_secrets.py ~/secure/voiceai-secrets.toml --account nonprod --profile voiceai-nonprod-admin --dry-run
python3 scripts/populate_secrets.py ~/secure/voiceai-secrets.toml --account nonprod --profile voiceai-nonprod-admin
```
The script checks that the profile belongs to `account_id`, shows the plan (secret IDs and key names, never values)
and writes after you type `yes`. Environment secrets that do not exist yet are listed as *skip*: they are written
when you run the same command after their data layer (7.2).

---

## 7. dev: first environment and first release

### 7.1 Data layer
Run `nonprod` / `data-dev` / `apply`: RDS, ElastiCache, S3, KMS, secrets (generated ones filled), Pod Identity roles,
ACM certificate (validated automatically through the zone), alarms. Confirm the SNS subscription e-mail that arrives
at `<alerts-email>`.

### 7.2 Environment secrets
**[laptop]** the `voiceai/dev/*` tables filled in `~/secure/voiceai-secrets.toml`, then the same command as 6.5:
```bash
python3 scripts/populate_secrets.py ~/secure/voiceai-secrets.toml --account nonprod --profile voiceai-nonprod-admin
```
The plan shows `write` for the three dev secrets; the platform secrets show `unchanged`.

### 7.3 Database roles
**[laptop]** `aws ssm start-session --profile voiceai-nonprod-admin --region <region> --target <admin_host_instance_id>`, then
**[admin host]**:
```bash
sudo -i
git clone https://github.com/<owner>/voice-ai-infrastructure.git /root/infra   # first time only
cd /root/infra && git pull && bash scripts/db-bootstrap.sh <nonprod-id> dev 80
aws eks update-kubeconfig --name voiceai-nonprod --region <region>           # first time only
kubectl get nodes
```

### 7.4 GitOps values for dev
**[laptop]** `terraform … -chdir=live/nonprod/data-dev output helm_values` (5.3). In a clone of
`voice-ai-gitops-nonprod`, on a branch, edit `environments/dev/values.yaml`:
- every key from `helm_values` (`publicHost`, `config.s3Bucket`, `ingress.certificateArn`, `api.forwardedAllowIps`,
  the four `networkPolicy` CIDR lists);
- `config.livekitUrl` = the dev LiveKit project URL;
- under the existing `smoke:` key add `enabled: false` **for the first release only**: the PostSync smoke test calls
  the public URL, whose DNS record can only be created after the first sync created the ALB (7.8 turns it back on).
  Do not add a second `smoke:` key.

Open a pull request, wait for `validate`, approve/merge. The *deployment-status* run of this merge waits for an
Argo CD verdict that cannot come yet (nothing is deployed before the first release) and fails — expected once.

### 7.5 Argo CD applications
**[admin host]**
```bash
git clone https://github.com/<owner>/voice-ai-gitops-nonprod.git /root/gitops-nonprod
cd /root/gitops-nonprod && git pull && bootstrap/apply.sh
kubectl -n argocd get applications      # voiceai-nonprod-root, then the dev/qa/staging it creates from main
```
dev, qa and staging report "path does not exist" until a release reaches them.

### 7.6 Application repository settings
**[browser]** `https://github.com/<owner>/voice-ai-application/settings/environments`:

| Environment | Deployment branches | Variables | Secret |
|---|---|---|---|
| `image-build` | Selected: `main` | `AWS_ACCOUNT_ID`=`<nonprod-id>`, `AWS_REGION`=`<region>`, `AWS_IMAGE_BUILD_ROLE_ARN`=`ci_role_arns["voiceai-nonprod-image-build"]`, `ECR_BACKEND_REPOSITORY`=`<nonprod-id>.dkr.ecr.<region>.amazonaws.com/voiceai/backend`, `ECR_FRONTEND_REPOSITORY`=`…/voiceai/frontend` | – |
| `dev` | Selected: `main` | `GITOPS_APP_ID`=gitops-bot App ID, `GITOPS_NONPROD_REPOSITORY_NAME`=`voice-ai-gitops-nonprod` | `GITOPS_APP_PRIVATE_KEY`=the gitops-bot `.pem` content |

Repository variable (`https://github.com/<owner>/voice-ai-application/settings/variables/actions`):
`RELEASE_ENABLED` = `true`. Until it is set, pushes to `main` run CI only.

### 7.7 First release
The release starts on a push to `main` that changes something outside `docs/` and `*.md` (an empty commit does not
trigger a workflow with path filters). The usual way: **[laptop]** in
`~/Voice-AI/voice-ai-application`, a branch with a small visible change (e.g. a UI text) → pull request into `main` → `ci`
runs → merge. Then watch
`https://github.com/<owner>/voice-ai-application/actions/workflows/release.yaml`: CI on the merged commit → images (build once,
Trivy, push with the commit SHA as immutable tag) → manifest → dev (commit to `voice-ai-gitops-nonprod`, then waits
for Argo CD's commit status `argocd/voiceai-dev`). In Argo CD: PreSync migration Job → rollout → Healthy.
Release ids look like `r<run number>-<sha7>`; note it.

### 7.8 DNS record, then the smoke test
1. `TF_VARS` → `data-dev.create_dns_record` = `true` → run `nonprod` / `data-dev` / `apply` (the record points at the
   ALB the controller created).
2. **[laptop]** `dig +short dev.<nonprod-zone>` returns addresses (if you queried the name before, negative caching
   can delay it by up to ~15 minutes); `https://dev.<nonprod-zone>` loads.
3. GitOps pull request removing `enabled: false` from `smoke:` in `environments/dev/values.yaml` → merge → Argo CD syncs,
   the PostSync smoke Job runs (`rollout, health, frontend, auth, websocket, telemetry, documents, call`) and the
   commit gets `argocd/voiceai-dev` = success.

### 7.9 LiveKit webhook
**[browser]** LiveKit Cloud → project `voiceai-dev` → *Settings* → *Webhooks* → *Create new webhook*: URL
`https://dev.<nonprod-zone>/webhooks/livekit`, signing API key = the dev key you stored. Try the app: dev and qa
are seeded with the demo accounts (published passwords) and the UK demo businesses' documents; staging and
production are not.

---

## 8. qa and staging
For `qa`, then `staging`, repeat 7.1 (data layer), 7.2 (that environment's tables in the values file, same command), 7.3
(`db-bootstrap.sh <nonprod-id> qa 80`) and 7.4 (values of that environment, again with `smoke.enabled: false`).
The Applications already exist.

**[browser]** `voice-ai-gitops-nonprod` environments (`…/settings/environments`): `promote-qa` and `promote-staging`
(deployment branches: `main`; optional reviewer), each with variable `GITOPS_APP_ID` and secret
`GITOPS_APP_PRIVATE_KEY` (gitops-bot App).

Promote: `https://github.com/<owner>/voice-ai-gitops-nonprod/actions/workflows/promote.yaml` → *Run workflow* →
release id, target `qa`, reason → the workflow checks that the release is verified in dev and opens a pull request →
approve and merge → Argo CD deploys qa. Then 7.8 for qa (`create_dns_record`, then re-enable the smoke test) and the
qa LiveKit webhook. Same for `staging` (requires the release to be verified in qa).

---

## 9. Production

### 9.1 Foundation and the cross-account image pull
1. Run `production` / `foundation` / `apply` (production-plan and production-apply both wait for your approval).
2. Read its outputs (`AWS_PROFILE=voiceai-production-admin`, `live/production/foundation`).
3. Non-prod `TF_VARS.foundation` → add
   `"production_promotion_role_arns": ["arn:aws:iam::<prod-id>:role/voiceai-production-image-promotion"]` → run
   `nonprod` / `foundation` / `apply` (the non-prod ECR repositories now allow exactly that role to pull).

### 9.2 Production runner
6.2 with the production profile, the production runner instance and `runner-setup.sh production …` (label
`voiceai-vpc-production`). A repository can have several runners; the labels keep them apart.

### 9.3 Platform
Run `production` / `platform` / `apply` (on the production runner), then 6.4.

### 9.4 Platform secrets
6.5 with the `[production]` table (`account_id` = `<prod-id>`): `--account production --profile voiceai-production-admin`.

### 9.5 Data layer, secrets, database roles, values, applications
1. Run `production` / `data-production` / `apply` (Multi-AZ RDS takes a while).
2. 7.2 for the `voiceai/production/*` tables: the same command as 9.4.
3. **[admin host]** of production: `bash scripts/db-bootstrap.sh <prod-id> production 250`;
   `aws eks update-kubeconfig --name voiceai-production --region <region>`.
4. `voice-ai-gitops-prod`: `environments/production/values.yaml` from
   `terraform … -chdir=live/production/data-production output helm_values`, the production LiveKit URL, and
   `enabled: false` under `smoke:` for the first deployment → pull request → approve → merge.
5. **[admin host]** `git clone https://github.com/<owner>/voice-ai-gitops-prod.git /root/gitops-production &&
   cd /root/gitops-production && bootstrap/apply.sh` (the root Application then creates `voiceai-production`)

### 9.6 Production GitOps repository settings
**[browser]** `https://github.com/<owner>/voice-ai-gitops-prod/settings/environments`:

| Environment | Deployment branches | Required reviewers | Variables | Secret |
|---|---|---|---|---|
| `production-read` | `main` | – | `PRODUCTION_BOT_APP_ID` | `PRODUCTION_BOT_PRIVATE_KEY` |
| `production` | `main` | you | `AWS_ACCOUNT_ID`=`<prod-id>`, `AWS_REGION`, `AWS_PROMOTION_ROLE_ARN`=production `ci_role_arns["voiceai-production-image-promotion"]`, `ECR_BACKEND_REPOSITORY`=`<prod-id>.dkr.ecr.<region>.amazonaws.com/voiceai/backend`, `ECR_FRONTEND_REPOSITORY`=`…/voiceai/frontend`, `NONPROD_AWS_ACCOUNT_ID`=`<nonprod-id>`, `PRODUCTION_BOT_APP_ID` | `PRODUCTION_BOT_PRIVATE_KEY` |

Repository variables (`…/settings/variables/actions`): `NONPROD_GITOPS_REPOSITORY`=`<owner>/voice-ai-gitops-nonprod`,
`NONPROD_GITOPS_REPOSITORY_NAME`=`voice-ai-gitops-nonprod`.

### 9.7 Promote to production
`https://github.com/<owner>/voice-ai-gitops-prod/actions/workflows/promote-production.yaml` → *Run workflow* →
release id (verified in staging), reason → the job proves `argocd/voiceai-staging` = success for that release in the
non-prod repository → **approve the `production` environment** → images are copied from non-prod ECR to production
ECR by digest (`crane`), digests verified → a pull request with the release record → approve as code owner → merge
→ Argo CD production sync (migration, rollout) → `argocd/voiceai-production` = success (*deployment-status* workflow).

### 9.8 DNS, smoke, webhook
7.8 and 7.9 for production (`data-production.create_dns_record`, then remove `smoke.enabled: false`, then the
webhook `https://app.<prod-zone>/webhooks/livekit` on the production LiveKit project).

### 9.9 Logging in to production
Production never seeds demo accounts. What exists: the synthetic monitoring account (credentials in Secrets Manager
`voiceai/production/smoke`). For a demo with the full data set, the deliberate, demo-only exception is
**[admin host]**:
```bash
kubectl -n production exec -it deploy/voiceai-api -- python -m app.scripts.seed --with-slots
# then immediately replace every published demo password (admin, the three business owners, the eight receptionists):
kubectl -n production exec -it deploy/voiceai-api -- python -m app.scripts.set_password admin@guptagu.demo
```
(the accounts are listed in `backend/app/scripts/seed.py`). The demo documents are never uploaded in production;
upload them through the knowledge base page if the demo needs them. A real production would get its users through the
operational process instead. Otherwise use qa for a demo call: it is seeded and runs the same release (staging is
not seeded either).

---

## 10. End-to-end check
- [ ] `https://dev|qa|staging.<nonprod-zone>` and `https://app.<prod-zone>` load; `/api/health` shows the release id.
- [ ] Argo CD: four environment Applications and the root of each cluster Synced/Healthy; the GitOps commits carry green `argocd/voiceai-<env>` statuses.
- [ ] A test call in dev or qa (seeded): the agent joins, speaks, a handoff reaches a receptionist.
- [ ] A document upload (S3) is searchable (ingestion worker, pgvector).
- [ ] Grafana Cloud shows metrics, logs and traces per environment and release.
- [ ] Budgets and alarms: SNS subscriptions confirmed.

Argo CD UI from your laptop (no public endpoint): **[admin host]**
`kubectl -n argocd port-forward svc/argo-cd-argocd-server 8080:443` (leave running), and **[laptop]**
```bash
aws ssm start-session --profile voiceai-nonprod-admin --region <region> --target <admin_host_instance_id> \
  --document-name AWS-StartPortForwardingSession --parameters '{"portNumber":["8080"],"localPortNumber":["8080"]}'
```
→ <https://localhost:8080> (self-signed certificate). Production: the same with the production profile and admin
host. Initial password: **[admin host]**
`kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d`
— change it after the first login ([argocd.md](argocd.md)).

---

## 11. Teardown (in this order)
Destroying in the wrong order leaves ALBs, volumes or namespaces that block the VPC and keep costing money.

1. **Stop traffic**: end test calls; stop load tests.
2. **Production ALB protection**: in `voice-ai-gitops-prod`, a pull request adding `deletionProtection: false`
   under the existing `ingress:` key of `environments/production/values.yaml` → merge (bypass, 4.5) → wait until Argo
   CD synced.
3. **Workloads** (deletes the root Application so that nothing is recreated, then the environments with their ALBs and
   retained Alloy volumes, then the Argo CD projects):
   **[admin host]** production: `bash /root/infra/scripts/teardown-workloads.sh production production`;
   non-prod: `bash /root/infra/scripts/teardown-workloads.sh nonprod dev qa staging` (`git pull` first).
4. **Data layers** (each: first an apply that switches protections off, then the destroy):
   1. `TF_VARS` of the layer → add `"allow_destroy": true` and set `"create_dns_record": false` → run the layer with
      operation `apply`. It deletes the public DNS record (the ALB it pointed at is gone; with `create_dns_record`
      still `true` the plan would fail looking the ALB up) and otherwise changes only deletion protection,
      force-destroy flags, secret recovery windows and KMS deletion windows. The production database is then deleted
      **without a final snapshot** — take a manual snapshot first if you want one, and delete it later.
   2. Run the same layer with operation `destroy` and confirm `destroy <account>/<layer>` (e.g.
      `destroy production/data-production`) → review the destroy plan → approve.
   Order: `data-production`, then `data-dev`, `data-qa`, `data-staging` (any order among them).
5. **Platform** (start the runner service first, 6.4): `allow_destroy` → apply → destroy, for production and
   non-prod.
6. **Runners**: **[runner host]** `cd /home/runner/actions-runner && sudo ./svc.sh stop && sudo ./svc.sh uninstall &&
   sudo -u runner ./config.sh remove` (removal token from the runners page), or delete them under
   `https://github.com/<owner>/voice-ai-infrastructure/settings/actions/runners`.
7. **Foundations**: `allow_destroy` → apply → destroy: production first, then non-prod (EKS, nodes, VPC, NAT, ECR with
   its images, hosts, CI roles).
8. **Check for leftovers** in both accounts, region `<region>` (all should be empty):
   ```bash
   p=voiceai-nonprod-admin   # then voiceai-production-admin
   aws elbv2 describe-load-balancers --profile $p --query 'LoadBalancers[].LoadBalancerName'
   aws ec2 describe-volumes --profile $p --query 'Volumes[].VolumeId'
   aws ec2 describe-nat-gateways --profile $p --filter Name=state,Values=available --query 'NatGateways[].NatGatewayId'
   aws ec2 describe-addresses --profile $p --query 'Addresses[].PublicIp'
   aws eks list-clusters --profile $p
   aws rds describe-db-instances --profile $p --query 'DBInstances[].DBInstanceIdentifier'
   aws rds describe-db-snapshots --profile $p --snapshot-type manual --query 'DBSnapshots[].DBSnapshotIdentifier'
   aws elasticache describe-replication-groups --profile $p --query 'ReplicationGroups[].ReplicationGroupId'
   aws resourcegroupstaggingapi get-resources --profile $p --tag-filters Key=Project,Values=voiceai --query 'ResourceTagMappingList[].ResourceARN'
   ```
   The tagging API can still list recently deleted resources and the KMS keys that wait for deletion (7 days).
9. **What stays on purpose** (small monthly cost, needed for the next provisioning): the bootstrap of each account
   (state bucket with its history, its KMS key, the Terraform roles, the GitHub OIDC provider), the hosted zones, the
   organisation and Identity Center, the GitHub repositories and Apps, LiveKit/Grafana accounts. In `TF_VARS` set
   `allow_destroy` back to `false` (or remove it) right away.
10. **Removing everything** instead: empty and delete the state buckets by hand with the administrator role (the
    Terraform roles cannot), delete the hosted zones, then close the member accounts in AWS Organizations (AWS keeps a
    closed account for a 90-day post-closure period, during which it can be reopened; see
    <https://docs.aws.amazon.com/accounts/latest/reference/manage-acct-closing.html>).

---

## 12. Provisioning again later
Bootstrap, zones, repositories, Apps and your secret values file still exist. Make sure `allow_destroy` is `false`, then:
1. Foundations: production first, then non-prod with `production_promotion_role_arns` already in its `TF_VARS` (the
   ECR policy needs the production role to exist), so no second non-prod run is needed.
2. Runners: the hosts are new instances → register again (6.2, 9.2).
3. Platforms → platform secrets again (6.5, 9.4): the secret containers are new (the teardown deleted them without
   a recovery window, so the names are free).
4. Data layers with `create_dns_record = false` → environment secrets again → `db-bootstrap.sh` (new, empty databases).
5. GitOps values: the ACM certificate ARNs are new → update `ingress.certificateArn` in every
   `environments/<env>/values.yaml` (with `smoke.enabled: false` again until DNS exists); in production remove the
   `ingress.deletionProtection: false` override.
6. `bootstrap/apply.sh` on both admin hosts. The environments still point at the old releases, whose images were
   deleted with ECR: their pods stay in `ImagePullBackOff` until a new release reaches them — merge a change into
   `main` of `voice-ai-application` (7.7), then promote it qa → staging → production as before. The new release ids are higher, so the
   promotion order checks accept them.
7. DNS records and smoke tests as in 7.8.

---

## 13. Troubleshooting the first run
| Symptom | Likely cause |
|---|---|
| `release` → *images*: `Not authorized to perform sts:AssumeRoleWithWebIdentity` | `application_repository`/`github_owner` in non-prod `TF_VARS.foundation` differ from the repository's `sub_claim_prefix` (5.1; ids and capitalisation included), or the job did not run in the `image-build` environment from `main` |
| `terraform-deploy` platform job stays *Queued* | runner offline/stopped (6.4) or registered for the other account |
| Plan fails: `TF_VARS has no entry for …` / destroy refused | the layer's key is missing in the **plan** environment's `TF_VARS`, or `allow_destroy` was not set/applied |
| ACM certificate stays *Pending validation* | wrong `route53_zone_id`, or the zone is not delegated (section 2) |
| `ExternalSecret` not ready, pods `CreateContainerConfigError` | platform or environment secrets not populated yet (6.5, 7.2), or the data layer not applied |
| Argo CD Application: path does not exist | no release has reached that environment yet (expected) |
| Only the root Application exists, no `voiceai-<env>` | Argo CD cannot read the repository (platform secret `argocd-repository`, 6.5), or the URL in `bootstrap/` names another owner (4.2): `kubectl -n argocd describe application voiceai-nonprod-root` |
| Migration Job fails with authentication errors | `db-bootstrap.sh` not run for that environment |
| Smoke Job fails on the first sync | DNS record not created yet: keep `smoke.enabled: false` until 7.8 |
| Voice agent never joins a call | LiveKit URL/keys of another environment, or `config.agentName` differs between api and voice |
| Teardown: namespace or Ingress hangs | production ALB still deletion-protected (step 11.2), or the controllers were destroyed before the workloads |
| Re-provisioning: "already exists" for a CloudWatch log group | a service recreated it after the destroy: delete the log group in CloudWatch, apply again |

Other runbooks: [runbooks.md](runbooks.md). Commands of every check: [verification.md](verification.md).
