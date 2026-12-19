{{/* Resource name of a component: voiceai-<component>. */}}
{{- define "voiceai.name" -}}
{{- .Values.nameOverride | default "voiceai" | trunc 40 | trimSuffix "-" -}}
{{- end -}}

{{- define "voiceai.fullname" -}}
{{- printf "%s-%s" (include "voiceai.name" .root) .component | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Labels on every object. */}}
{{- define "voiceai.labels" -}}
app.kubernetes.io/name: {{ include "voiceai.name" .root }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
app.kubernetes.io/part-of: voiceai
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
app.kubernetes.io/version: {{ .root.Values.release.id | default .root.Chart.AppVersion | quote }}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
voiceai.io/environment: {{ .root.Values.environment | quote }}
{{- with .root.Values.commonLabels }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{/* Immutable selector labels (never include the version). */}}
{{- define "voiceai.selectorLabels" -}}
app.kubernetes.io/name: {{ include "voiceai.name" .root }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{/* <repository>@sha256:<digest>; the schema refuses anything without a digest. */}}
{{- define "voiceai.image" -}}
{{- $img := index .root.Values.images .image -}}
{{- if $img.tag -}}
{{- printf "%s:%s@%s" $img.repository $img.tag $img.digest -}}
{{- else -}}
{{- printf "%s@%s" $img.repository $img.digest -}}
{{- end -}}
{{- end -}}

{{/* Secret names of the Secrets Manager entries: explicit value or voiceai/<env>/<name>. */}}
{{- define "voiceai.secretKey" -}}
{{- $explicit := index .root.Values.externalSecrets.keys .key -}}
{{- if $explicit -}}{{ $explicit }}{{- else -}}{{ printf "voiceai/%s/%s" .root.Values.environment .default }}{{- end -}}
{{- end -}}

{{/* Public origin of the environment. */}}
{{- define "voiceai.publicUrl" -}}
{{- printf "https://%s" .Values.publicHost -}}
{{- end -}}

{{/* ALB deletion protection: ingress.deletionProtection when set (true/false), otherwise on in production only. */}}
{{- define "voiceai.albDeletionProtection" -}}
{{- $p := .Values.ingress.deletionProtection -}}
{{- if kindIs "bool" $p -}}{{ $p }}{{- else -}}{{ eq .Values.environment "production" }}{{- end -}}
{{- end -}}

{{- define "voiceai.podSecurityContext" -}}
{{- $ctx := deepCopy .root.Values.podSecurityContext -}}
{{- $_ := set $ctx "runAsUser" .uid -}}
{{- $_ := set $ctx "runAsGroup" .uid -}}
{{- if .fsGroup }}{{- $_ := set $ctx "fsGroup" .fsGroup -}}{{- end }}
{{- toYaml $ctx -}}
{{- end -}}

{{/* Environment shared by the Python workloads: downward API identity + release identity. */}}
{{- define "voiceai.identityEnv" -}}
- name: K8S_POD_NAME
  valueFrom: {fieldRef: {fieldPath: metadata.name}}
- name: K8S_NAMESPACE
  valueFrom: {fieldRef: {fieldPath: metadata.namespace}}
- name: K8S_NODE_NAME
  valueFrom: {fieldRef: {fieldPath: spec.nodeName}}
- name: APP_RELEASE
  value: {{ .Values.release.id | quote }}
- name: APP_GIT_SHA
  value: {{ .Values.release.gitSha | quote }}
{{- end -}}

{{/* Extra env from a map (sorted for stable renders). */}}
{{- define "voiceai.extraEnv" -}}
{{- range $k, $v := . }}
- name: {{ $k }}
  value: {{ $v | quote }}
{{- end }}
{{- end -}}

{{/* Writable scratch space for read-only root filesystems. */}}
{{- define "voiceai.scratchVolumes" -}}
- name: tmp
  emptyDir: {sizeLimit: 512Mi}
- name: home
  emptyDir: {sizeLimit: 256Mi}
{{- end -}}

{{- define "voiceai.scratchMounts" -}}
- name: tmp
  mountPath: /tmp
- name: home
  mountPath: /home/appuser
{{- end -}}

{{/* Soft spreading over zones and nodes. */}}
{{- define "voiceai.topologySpread" -}}
{{- if .root.Values.topologySpread.enabled }}
topologySpreadConstraints:
  - maxSkew: 1
    topologyKey: topology.kubernetes.io/zone
    whenUnsatisfiable: ScheduleAnyway
    labelSelector:
      matchLabels:
        {{- include "voiceai.selectorLabels" . | nindent 8 }}
  - maxSkew: 1
    topologyKey: kubernetes.io/hostname
    whenUnsatisfiable: ScheduleAnyway
    labelSelector:
      matchLabels:
        {{- include "voiceai.selectorLabels" . | nindent 8 }}
{{- end }}
{{- end -}}

{{/* nodeSelector / tolerations / affinity of a component values block. */}}
{{- define "voiceai.scheduling" -}}
{{- with .nodeSelector }}
nodeSelector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .tolerations }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .affinity }}
affinity:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{/* Fail rendering early on missing required values (the schema covers types; this covers combinations). */}}
{{- define "voiceai.validate" -}}
{{- if and .Values.ingress.enabled (not .Values.publicHost) -}}
{{- fail "publicHost is required when ingress.enabled" -}}
{{- end -}}
{{- if and .Values.externalSecrets.enabled (not .Values.externalSecrets.clusterSecretStore) -}}
{{- fail "externalSecrets.clusterSecretStore is required when externalSecrets.enabled" -}}
{{- end -}}
{{- if and .Values.ingress.enabled (not .Values.ingress.certificateArn) -}}
{{- fail "ingress.certificateArn is required when ingress.enabled (HTTPS only)" -}}
{{- end -}}
{{- if and .Values.networkPolicy.enabled (not .Values.networkPolicy.dataCidrs) -}}
{{- fail "networkPolicy.dataCidrs (database subnets) is required when networkPolicy.enabled" -}}
{{- end -}}
{{- $alloyLimit := toString .Values.alloy.resources.limits.memory -}}
{{- if and .Values.alloy.enabled (hasSuffix "Mi" $alloyLimit) (ge (int .Values.alloy.memoryLimitMiB) (int (trimSuffix "Mi" $alloyLimit))) -}}
{{- fail "alloy.memoryLimitMiB must stay below alloy.resources.limits.memory" -}}
{{- end -}}
{{- end -}}

{{/* Checkov findings that are deliberate, with the reason (rendered as checkov.io/skipN annotations). */}}
{{- define "voiceai.checkovSkips" -}}
{{- $env := "CKV_K8S_35=Secrets are env vars by design: pydantic-settings reads them; each pod gets only its own Secret" -}}
{{- $skips := dict
  "api" (list $env)
  "voice" (list $env)
  "ingestion" (list $env "CKV_K8S_8=No liveness: a broker-dependent probe would restart workers mid-task during a Redis outage" "CKV_K8S_9=No Service, nothing routes to it: readiness is meaningless")
  "dispatcher" (list $env "CKV_K8S_9=No Service, nothing routes to it: liveness uses its heartbeat file")
  "migrations" (list $env)
  "smoke" (list $env "CKV_K8S_38=Needs a token for its read-only rollout check (Role limited to get/list in the namespace)")
  "alloy" (list $env "CKV_K8S_40=Runs as the image's alloy user (473), non-root")
  "frontend" (list "CKV_K8S_40=Runs as the image's nginx user (101), non-root")
-}}
{{- range $i, $s := (index $skips .component | default list) }}
checkov.io/skip{{ add1 $i }}: {{ $s | quote }}
{{- end }}
{{- end -}}
