{{/* ---------- names and labels ---------- */}}

{{- define "traceguard.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "traceguard.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 50 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 50 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 50 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* Name of one component's objects: <fullname>-<component>. Call with (list $ "api"). */}}
{{- define "traceguard.componentName" -}}
{{- $root := index . 0 -}}
{{- printf "%s-%s" (include "traceguard.fullname" $root) (index . 1) | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "traceguard.version" -}}
{{- $tag := .Values.image.tag | default "" | toString -}}
{{- default .Chart.AppVersion $tag | replace "+" "_" | replace "@" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "traceguard.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
app.kubernetes.io/name: {{ include "traceguard.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ include "traceguard.version" . | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: traceguard
{{- end -}}

{{/* Selector labels of one component. Call with (list $ "api"). */}}
{{- define "traceguard.selectorLabels" -}}
{{- $root := index . 0 -}}
app.kubernetes.io/name: {{ include "traceguard.name" $root }}
app.kubernetes.io/instance: {{ $root.Release.Name }}
app.kubernetes.io/component: {{ index . 1 }}
{{- end -}}

{{/* All labels of one component. Call with (list $ "api"). */}}
{{- define "traceguard.componentLabels" -}}
{{ include "traceguard.labels" (index . 0) }}
app.kubernetes.io/component: {{ index . 1 }}
{{- end -}}

{{/* ---------- images ---------- */}}

{{/*
Image reference "repository:tag", "repository@digest" or "repository:tag@digest".
Rendering FAILS when there is no digest and the tag is empty or "latest", or when the repository
itself carries a tag. Call with (dict "image" .Values.image "what" "image").
*/}}
{{- define "traceguard.image" -}}
{{- $img := .image -}}
{{- $what := .what -}}
{{- $repo := $img.repository | default "" | toString -}}
{{- $tag := $img.tag | default "" | toString -}}
{{- $digest := $img.digest | default "" | toString -}}
{{- if not $repo -}}
{{- fail (printf "%s.repository must be set" $what) -}}
{{- end -}}
{{- if regexMatch ":[^/]*$" $repo -}}
{{- fail (printf "%s.repository must not contain a tag (%s): use %s.tag or %s.digest" $what $repo $what $what) -}}
{{- end -}}
{{- if eq $tag "latest" -}}
{{- fail (printf "%s.tag must not be \"latest\": pin a version or a digest" $what) -}}
{{- end -}}
{{- if $digest -}}
{{- if not (regexMatch "^sha256:[a-f0-9]{64}$" $digest) -}}
{{- fail (printf "%s.digest must look like sha256:<64 hex>" $what) -}}
{{- end -}}
{{- if $tag -}}
{{- printf "%s:%s@%s" $repo $tag $digest -}}
{{- else -}}
{{- printf "%s@%s" $repo $digest -}}
{{- end -}}
{{- else -}}
{{- if not $tag -}}
{{- fail (printf "%s.tag is empty: set a version tag (for example --set %s.tag=0.1.0) or %s.digest" $what $what $what) -}}
{{- end -}}
{{- printf "%s:%s" $repo $tag -}}
{{- end -}}
{{- end -}}

{{/* ---------- environment helpers ---------- */}}

{{- define "traceguard.prodLike" -}}
{{- if has .Values.environment (list "staging" "prod") -}}true{{- end -}}
{{- end -}}

{{- define "traceguard.kafkaSasl" -}}
{{- if has .Values.kafka.securityProtocol (list "SASL_SSL" "SASL_PLAINTEXT") -}}true{{- end -}}
{{- end -}}

{{- define "traceguard.kafkaTls" -}}
{{- if has .Values.kafka.securityProtocol (list "SSL" "SASL_SSL") -}}true{{- end -}}
{{- end -}}

{{/* A numeric setting as an env value. Helm reads YAML numbers as floats, so an integral value
     is printed as an integer (1000000, not 1e+06); a fractional one keeps its fraction. Anything
     that is not a number fails the render instead of becoming 0. Call with (list value "name"). */}}
{{- define "traceguard.num" -}}
{{- $v := index . 0 -}}
{{- $name := index . 1 -}}
{{- if kindIs "string" $v -}}
{{- if regexMatch "^[0-9]+(\\.[0-9]+)?$" $v -}}{{ $v }}{{- else -}}{{ fail (printf "%s must be a number (got %q)" $name $v) }}{{- end -}}
{{- else if or (kindIs "float64" $v) (kindIs "int64" $v) (kindIs "int" $v) -}}
{{- if eq (float64 $v) (float64 (int64 $v)) -}}{{ int64 $v }}{{- else -}}{{ $v }}{{- end -}}
{{- else -}}
{{- fail (printf "%s must be a number" $name) -}}
{{- end -}}
{{- end -}}

{{/* ---------- validation (rendered once from templates/validate.yaml) ---------- */}}

{{- define "traceguard.validate" -}}
{{- $v := .Values -}}
{{- if not (has $v.environment (list "dev" "test" "staging" "prod")) -}}
{{- fail (printf "environment must be dev, test, staging or prod (got %q)" $v.environment) -}}
{{- end -}}
{{- if not (has $v.auth.mode (list "none" "oidc")) -}}
{{- fail "auth.mode must be none or oidc" -}}
{{- end -}}
{{- if not (has $v.kafka.securityProtocol (list "PLAINTEXT" "SSL" "SASL_SSL" "SASL_PLAINTEXT")) -}}
{{- fail "kafka.securityProtocol must be PLAINTEXT, SSL, SASL_SSL or SASL_PLAINTEXT" -}}
{{- end -}}
{{- if not $v.kafka.bootstrap -}}
{{- fail "kafka.bootstrap is required (host:port[,host:port])" -}}
{{- end -}}
{{- if and (include "traceguard.kafkaSasl" .) (not $v.kafka.sasl.existingSecret) -}}
{{- fail "kafka.sasl.existingSecret is required for SASL_SSL / SASL_PLAINTEXT" -}}
{{- end -}}
{{- if eq $v.auth.mode "oidc" -}}
{{- if or (not $v.auth.oidc.issuer) (not $v.auth.oidc.audience) -}}
{{- fail "auth.oidc.issuer and auth.oidc.audience are required when auth.mode=oidc" -}}
{{- end -}}
{{- end -}}
{{- /* prod-only rules come before the shared staging/prod rules so prod gets its exact messages. */ -}}
{{- if eq $v.environment "prod" -}}
{{- if $v.localDevelopment -}}
{{- fail "localDevelopment values (values-local.yaml) must never be used in prod" -}}
{{- end -}}
{{- if or (eq (toString $v.image.pullPolicy) "Never") (eq (toString $v.web.image.pullPolicy) "Never") -}}
{{- fail "image pullPolicy Never (locally loaded images) is not allowed in prod" -}}
{{- end -}}
{{- if $v.agent.rbac.allowActions -}}
{{- fail "agent.rbac.allowActions must be false in prod" -}}
{{- end -}}
{{- /* Encryption in transit: Kafka over TLS, the IdP and the browser origins over HTTPS. */ -}}
{{- if $v.kafka.allowPlaintext -}}
{{- fail "kafka.allowPlaintext must be false in prod" -}}
{{- end -}}
{{- if not (has $v.kafka.securityProtocol (list "SSL" "SASL_SSL")) -}}
{{- fail "kafka.securityProtocol must be SSL or SASL_SSL in prod" -}}
{{- end -}}
{{- /* "https://" followed by a host: a bare "https://" does not count as an https URL. */ -}}
{{- $httpsUrl := "^https://[^/\\s]+" -}}
{{- if and (eq $v.auth.mode "oidc") (not (regexMatch $httpsUrl (toString $v.auth.oidc.issuer))) -}}
{{- fail "auth.oidc.issuer must be an https:// URL in prod" -}}
{{- end -}}
{{- if and $v.authProxy.enabled (not (regexMatch $httpsUrl (toString $v.authProxy.oidcIssuerUrl))) -}}
{{- fail "authProxy.oidcIssuerUrl must be an https:// URL in prod" -}}
{{- end -}}
{{- if $v.corsOrigins -}}
{{- range $origin := splitList "," (toString $v.corsOrigins) -}}
{{- if not (regexMatch $httpsUrl (trim $origin)) -}}
{{- fail "corsOrigins must list https:// origins only in prod" -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- $required := dict
  "image.repository" $v.image.repository
  "image.tag" $v.image.tag
  "web.image.repository" $v.web.image.repository
  "web.image.tag" $v.web.image.tag
  "kafka.bootstrap" $v.kafka.bootstrap
  "auth.oidc.issuer" $v.auth.oidc.issuer
  "auth.oidc.audience" $v.auth.oidc.audience
  "corsOrigins" $v.corsOrigins
  "agent.database.existingSecret" $v.agent.database.existingSecret
  "kafka.sasl.existingSecret" $v.kafka.sasl.existingSecret
  "ingress.host" $v.ingress.host
  "ingress.tls.secretName" $v.ingress.tls.secretName
-}}
{{- range $name, $value := $required -}}
{{- if contains "__REPLACE_ME__" (toString $value) -}}
{{- fail (printf "%s still contains the production placeholder __REPLACE_ME__" $name) -}}
{{- end -}}
{{- end -}}
{{- if not $v.ingress.enabled -}}
{{- fail "ingress.enabled must be true in prod; terminate HTTPS at the configured ingress" -}}
{{- end -}}
{{- if not $v.ingress.tls.enabled -}}
{{- fail "ingress.tls.enabled must be true in prod" -}}
{{- end -}}
{{- end -}}
{{- if include "traceguard.prodLike" . -}}
{{- if ne $v.auth.mode "oidc" -}}
{{- fail (printf "auth.mode must be oidc in %s" $v.environment) -}}
{{- end -}}
{{- if or (not $v.corsOrigins) (contains "*" $v.corsOrigins) -}}
{{- fail (printf "corsOrigins must be an explicit origin list (no \"*\") in %s" $v.environment) -}}
{{- end -}}
{{- if and (has $v.kafka.securityProtocol (list "PLAINTEXT" "SASL_PLAINTEXT")) (not $v.kafka.allowPlaintext) -}}
{{- fail (printf "kafka.securityProtocol=%s is unencrypted: use SSL/SASL_SSL or set kafka.allowPlaintext=true explicitly" $v.kafka.securityProtocol) -}}
{{- end -}}
{{- if and $v.agent.enabled (not $v.agent.database.existingSecret) -}}
{{- fail (printf "agent.database.existingSecret (a Secret holding a postgresql:// URL) is required in %s" $v.environment) -}}
{{- end -}}
{{- if not $v.modelRequired -}}
{{- fail (printf "modelRequired must be true in %s (no silent fallback mode)" $v.environment) -}}
{{- end -}}
{{- end -}}
{{- if and $v.agent.enabled (not $v.agent.database.existingSecret) (not $v.agent.database.devSqlite) -}}
{{- fail "agent.database.existingSecret is required (or agent.database.devSqlite=true for a throwaway dev database)" -}}
{{- end -}}
{{- if $v.authProxy.enabled -}}
{{- if or (not $v.authProxy.existingSecret) (not $v.authProxy.oidcIssuerUrl) -}}
{{- fail "authProxy.existingSecret and authProxy.oidcIssuerUrl are required when authProxy.enabled" -}}
{{- end -}}
{{- if not $v.web.enabled -}}
{{- fail "authProxy needs web.enabled (it proxies to the web gateway)" -}}
{{- end -}}
{{- end -}}
{{- if and $v.ingress.enabled (not $v.ingress.host) -}}
{{- fail "ingress.host is required when ingress.enabled" -}}
{{- end -}}
{{- end -}}

{{/* ---------- pod building blocks ---------- */}}

{{- define "traceguard.podSecurityContext" -}}
runAsNonRoot: true
runAsUser: 10001
runAsGroup: 10001
fsGroup: 10001
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- define "traceguard.containerSecurityContext" -}}
runAsNonRoot: true
runAsUser: 10001
runAsGroup: 10001
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
privileged: false
capabilities:
  drop: ["ALL"]
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{/* preStop sleep (native sleep action, Kubernetes >= 1.30: works in images without a shell). */}}
{{- define "traceguard.lifecycle" -}}
{{- if gt (int .Values.pod.preStopSleepSeconds) 0 }}
lifecycle:
  preStop:
    sleep:
      seconds: {{ int .Values.pod.preStopSleepSeconds }}
{{- end }}
{{- end -}}

{{/* Scheduling: pull secrets, node selection, spread over nodes and zones.
     Call with (list $ "api" .Values.api). */}}
{{- define "traceguard.scheduling" -}}
{{- $root := index . 0 -}}
{{- $component := index . 1 -}}
{{- $cfg := index . 2 | default dict -}}
{{- with $root.Values.imagePullSecrets }}
imagePullSecrets:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with ($cfg.nodeSelector | default $root.Values.pod.nodeSelector) }}
nodeSelector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with ($cfg.tolerations | default $root.Values.pod.tolerations) }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- if $cfg.affinity }}
affinity:
  {{- toYaml $cfg.affinity | nindent 2 }}
{{- else }}
affinity:
  podAntiAffinity:
    preferredDuringSchedulingIgnoredDuringExecution:
      - weight: 100
        podAffinityTerm:
          topologyKey: kubernetes.io/hostname
          labelSelector:
            matchLabels:
              {{- include "traceguard.selectorLabels" (list $root $component) | nindent 14 }}
{{- end }}
topologySpreadConstraints:
  - maxSkew: 1
    topologyKey: topology.kubernetes.io/zone
    whenUnsatisfiable: ScheduleAnyway
    labelSelector:
      matchLabels:
        {{- include "traceguard.selectorLabels" (list $root $component) | nindent 8 }}
  - maxSkew: 1
    topologyKey: kubernetes.io/hostname
    whenUnsatisfiable: ScheduleAnyway
    labelSelector:
      matchLabels:
        {{- include "traceguard.selectorLabels" (list $root $component) | nindent 8 }}
{{- end -}}

{{- define "traceguard.rollingUpdate" -}}
strategy:
  type: RollingUpdate
  rollingUpdate:
    maxUnavailable: 0
    maxSurge: 1
{{- end -}}

{{/* ---------- backend (api / predictor / agent / migrate) env and volumes ---------- */}}

{{- define "traceguard.backendEnv" -}}
{{- $v := .Values -}}
- name: TG_ENV
  value: {{ $v.environment | quote }}
- name: TG_DOCS_ENABLED
  value: {{ $v.docsEnabled | toString | quote }}
- name: TG_CORS_ORIGINS
  value: {{ $v.corsOrigins | default "" | quote }}
- name: TG_AUTH_MODE
  value: {{ $v.auth.mode | quote }}
{{- if eq $v.auth.mode "oidc" }}
- name: TG_OIDC_ISSUER
  value: {{ $v.auth.oidc.issuer | quote }}
- name: TG_OIDC_AUDIENCE
  value: {{ $v.auth.oidc.audience | quote }}
{{- with $v.auth.oidc.jwksUrl }}
- name: TG_OIDC_JWKS_URL
  value: {{ . | quote }}
{{- end }}
{{- if $v.auth.oidc.jwksFile.existingSecret }}
- name: TG_OIDC_JWKS_FILE
  value: /etc/traceguard/oidc/jwks.json
{{- end }}
- name: TG_OIDC_ALGORITHMS
  value: {{ $v.auth.oidc.algorithms | quote }}
- name: TG_OIDC_ROLES_CLAIM
  value: {{ $v.auth.oidc.rolesClaim | quote }}
{{- with $v.auth.oidc.roleMap }}
- name: TG_OIDC_ROLE_MAP
  value: {{ toJson . | quote }}
{{- end }}
- name: TG_OIDC_LEEWAY_S
  value: {{ include "traceguard.num" (list $v.auth.oidc.leewaySeconds "auth.oidc.leewaySeconds") | quote }}
- name: TG_OIDC_SUBJECT_CLAIM
  value: {{ $v.auth.oidc.subjectClaim | quote }}
- name: TG_OIDC_NAME_CLAIM
  value: {{ $v.auth.oidc.nameClaim | quote }}
{{- else }}
- name: TG_DEV_ROLE
  value: {{ $v.auth.devRole | quote }}
{{- end }}
- name: TG_KAFKA_BOOTSTRAP
  value: {{ $v.kafka.bootstrap | quote }}
- name: TG_KAFKA_SECURITY_PROTOCOL
  value: {{ $v.kafka.securityProtocol | quote }}
- name: TG_KAFKA_ALLOW_PLAINTEXT
  value: {{ $v.kafka.allowPlaintext | toString | quote }}
{{- if include "traceguard.kafkaSasl" . }}
- name: TG_KAFKA_SASL_MECHANISM
  value: {{ $v.kafka.sasl.mechanism | quote }}
- name: TG_KAFKA_SASL_USERNAME_FILE
  value: /etc/traceguard/kafka-sasl/username
- name: TG_KAFKA_SASL_PASSWORD_FILE
  value: /etc/traceguard/kafka-sasl/password
{{- end }}
{{- if and (include "traceguard.kafkaTls" .) $v.kafka.tls.existingSecret }}
{{- if $v.kafka.tls.caKey }}
- name: TG_KAFKA_SSL_CA_LOCATION
  value: /etc/traceguard/kafka-tls/ca.crt
{{- end }}
{{- if and $v.kafka.tls.certKey $v.kafka.tls.keyKey }}
- name: TG_KAFKA_SSL_CERT_LOCATION
  value: /etc/traceguard/kafka-tls/tls.crt
- name: TG_KAFKA_SSL_KEY_LOCATION
  value: /etc/traceguard/kafka-tls/tls.key
{{- end }}
{{- end }}
- name: TG_TOPIC_SPANS
  value: {{ $v.kafka.topics.spans | quote }}
- name: TG_TOPIC_RISK
  value: {{ $v.kafka.topics.risk | quote }}
- name: TG_TOPIC_ALERTS
  value: {{ $v.kafka.topics.alerts | quote }}
- name: TG_TOPIC_DLQ
  value: {{ $v.kafka.topics.dlq | quote }}
- name: TG_KAFKA_GROUP_PREDICTOR
  value: {{ $v.kafka.groups.predictor | quote }}
- name: TG_KAFKA_GROUP_AGENT
  value: {{ $v.kafka.groups.agent | quote }}
- name: TG_MODEL_REQUIRED
  value: {{ $v.modelRequired | toString | quote }}
{{- with $v.extraEnv }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{- define "traceguard.backendVolumeMounts" -}}
{{- $v := .Values -}}
- name: tmp
  mountPath: /tmp
{{- if include "traceguard.kafkaSasl" . }}
- name: kafka-sasl
  mountPath: /etc/traceguard/kafka-sasl
  readOnly: true
{{- end }}
{{- if and (include "traceguard.kafkaTls" .) $v.kafka.tls.existingSecret }}
- name: kafka-tls
  mountPath: /etc/traceguard/kafka-tls
  readOnly: true
{{- end }}
{{- if and (eq $v.auth.mode "oidc") $v.auth.oidc.jwksFile.existingSecret }}
- name: oidc-jwks
  mountPath: /etc/traceguard/oidc
  readOnly: true
{{- end }}
{{- end -}}

{{- define "traceguard.backendVolumes" -}}
{{- $v := .Values -}}
- name: tmp
  emptyDir:
    sizeLimit: {{ $v.pod.tmpSizeLimit }}
{{- if include "traceguard.kafkaSasl" . }}
- name: kafka-sasl
  secret:
    secretName: {{ $v.kafka.sasl.existingSecret }}
    defaultMode: 0440
    items:
      - {key: {{ $v.kafka.sasl.usernameKey }}, path: username}
      - {key: {{ $v.kafka.sasl.passwordKey }}, path: password}
{{- end }}
{{- if and (include "traceguard.kafkaTls" .) $v.kafka.tls.existingSecret }}
- name: kafka-tls
  secret:
    secretName: {{ $v.kafka.tls.existingSecret }}
    defaultMode: 0440
    items:
      {{- if $v.kafka.tls.caKey }}
      - {key: {{ $v.kafka.tls.caKey }}, path: ca.crt}
      {{- end }}
      {{- if and $v.kafka.tls.certKey $v.kafka.tls.keyKey }}
      - {key: {{ $v.kafka.tls.certKey }}, path: tls.crt}
      - {key: {{ $v.kafka.tls.keyKey }}, path: tls.key}
      {{- end }}
{{- end }}
{{- if and (eq $v.auth.mode "oidc") $v.auth.oidc.jwksFile.existingSecret }}
- name: oidc-jwks
  secret:
    secretName: {{ $v.auth.oidc.jwksFile.existingSecret }}
    defaultMode: 0440
    items:
      - {key: {{ $v.auth.oidc.jwksFile.key }}, path: jwks.json}
{{- end }}
{{- end -}}

{{/* Agent database: a secret file (TG_DATABASE_URL_FILE) or, in dev only, sqlite in /tmp. */}}
{{- define "traceguard.dbEnv" -}}
{{- if .Values.agent.database.existingSecret }}
- name: TG_DATABASE_URL_FILE
  value: /etc/traceguard/db/url
{{- else }}
- name: TG_DATABASE_URL
  value: sqlite:////tmp/traceguard.db
{{- end }}
- name: TG_DB_POOL_MIN
  value: {{ include "traceguard.num" (list .Values.agent.database.poolMin "agent.database.poolMin") | quote }}
- name: TG_DB_POOL_MAX
  value: {{ include "traceguard.num" (list .Values.agent.database.poolMax "agent.database.poolMax") | quote }}
{{- end -}}

{{- define "traceguard.dbVolumeMount" -}}
{{- if .Values.agent.database.existingSecret }}
- name: db-url
  mountPath: /etc/traceguard/db
  readOnly: true
{{- end }}
{{- end -}}

{{- define "traceguard.dbVolume" -}}
{{- if .Values.agent.database.existingSecret }}
- name: db-url
  secret:
    secretName: {{ .Values.agent.database.existingSecret }}
    defaultMode: 0440
    items:
      - {key: {{ .Values.agent.database.key }}, path: url}
{{- end }}
{{- end -}}
