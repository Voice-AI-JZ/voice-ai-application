#!/usr/bin/env bash
# Remove the voiceai environments of ONE cluster before its Terraform layers are destroyed (teardown). Run on the admin
# host of that account (SSM session; kubectl context of the cluster: aws eks update-kubeconfig --name voiceai-<group>):
#
#   scripts/teardown-workloads.sh nonprod dev qa staging
#   scripts/teardown-workloads.sh production production
#
# Why: Terraform does not own what the cluster created in AWS. The AWS Load Balancer Controller created one ALB (with
# target groups and security groups) per environment, and the EBS CSI driver created the Alloy queue volumes (the
# StatefulSet keeps its PVCs on purpose). They must be deleted while those controllers still run. Otherwise the
# platform/foundation destroy hangs on namespaces or on the VPC, and the ALBs and volumes keep costing money.
#
# Per environment: Argo CD deletes everything the Application deployed (cascade), the script waits until the Ingress
# is gone (the controller deleted the ALB), deletes the remaining PVCs and waits for their volumes. When no
# Application is left, it deletes the AppProject. Databases, Redis, buckets and secrets are NOT touched (data layers).
#
# Production ALBs have deletion protection: first set `deletionProtection: false` under `ingress:` in
# environments/production/values.yaml of the production GitOps repository and let Argo CD sync it. The script refuses
# to start while an Ingress still asks for deletion protection.
set -euo pipefail

usage="usage: teardown-workloads.sh <nonprod|production> <env>..."
group="${1:?$usage}"
shift
(($# > 0)) || { echo "$usage" >&2; exit 2; }
case "$group" in
  nonprod | production) ;;
  *) echo "$usage" >&2; exit 2 ;;
esac
cluster="voiceai-${group}"

context="$(kubectl config current-context)"
[[ "$context" == *"cluster/${cluster}" ]] || { echo "kubectl context is '${context}', expected the ${cluster} cluster" >&2; exit 1; }

# wait_until_empty <description> <timeout seconds> <command printing the remaining objects...>
wait_until_empty() {
  local what="$1" deadline=$((SECONDS + $2))
  shift 2
  while [[ -n "$("$@")" ]]; do
    ((SECONDS < deadline)) || { echo "timed out waiting for ${what} to be deleted; still there:" >&2; "$@" >&2; return 1; }
    sleep 10
  done
}
ingresses() { kubectl -n "$1" get ingress -o name 2> /dev/null; }
pvcs() { kubectl -n "$1" get pvc -o name 2> /dev/null; }
volumes_of() { kubectl get pv -o jsonpath="{range .items[?(@.spec.claimRef.namespace==\"$1\")]}{.metadata.name}{\"\\n\"}{end}"; }

for env in "$@"; do
  attributes="$(kubectl -n "$env" get ingress -o jsonpath='{range .items[*]}{.metadata.annotations.alb\.ingress\.kubernetes\.io/load-balancer-attributes}{"\n"}{end}' 2> /dev/null || true)"
  if grep -q 'deletion_protection.enabled=true' <<< "$attributes"; then
    echo "${env}: the ALB is deletion-protected. Set deletionProtection: false under ingress: in environments/${env}/values.yaml (GitOps PR)," >&2
    echo "wait until Argo CD synced it, then run this again." >&2
    exit 1
  fi
done

echo "This deletes the environments [$*] of ${cluster}: workloads, their ALBs and volumes (data stores stay)."
read -r -p "Type the cluster name to continue: " answer
[[ "$answer" == "$cluster" ]] || { echo "aborted"; exit 1; }

for env in "$@"; do
  app="voiceai-${env}"
  if kubectl -n argocd get application "$app" > /dev/null 2>&1; then
    echo "${env}: deleting Application ${app} and everything it deployed"
    # The Applications have no resources finalizer (deleting one must never delete an environment by accident);
    # adding it now makes Argo CD delete the resources and wait for them.
    kubectl -n argocd patch application "$app" --type merge \
      -p '{"metadata":{"finalizers":["resources-finalizer.argocd.argoproj.io"]}}'
    # Voice workers drain active calls first (terminationGracePeriodSeconds): end test calls before a teardown.
    kubectl -n argocd delete application "$app" --wait=true --timeout=45m
  fi
  echo "${env}: waiting for the Ingress, i.e. for the controller to delete the ALB"
  wait_until_empty "the Ingress of ${env}" 900 ingresses "$env"
  echo "${env}: deleting the remaining volume claims (Alloy queue)"
  kubectl -n "$env" delete pvc --all --wait=false
  wait_until_empty "the volume claims of ${env}" 600 pvcs "$env"
  wait_until_empty "the EBS volumes of ${env}" 600 volumes_of "$env"
  echo "${env}: done"
done

if [[ -z "$(kubectl -n argocd get applications -o name 2> /dev/null)" ]] &&
  kubectl -n argocd get appproject "$cluster" > /dev/null 2>&1; then
  echo "no Application left: deleting the AppProject ${cluster}"
  kubectl -n argocd delete appproject "$cluster" --wait=true --timeout=5m
fi

echo "Workloads removed. Next: destroy the data layers, then platform, then foundation (docs/aws/setup-guide.md)."
