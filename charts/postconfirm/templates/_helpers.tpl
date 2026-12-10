{{/*
Expand the name of the chart.
*/}}
{{- define "postconfirm.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
We truncate at 63 chars because some Kubernetes name fields are limited to this (by the DNS naming spec).
If release name contains chart name it will be used as a full name.
*/}}
{{- define "postconfirm.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Create chart name and version as used by the chart label.
*/}}
{{- define "postconfirm.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "postconfirm.labels" -}}
helm.sh/chart: {{ include "postconfirm.chart" . }}
{{ include "postconfirm.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels
*/}}
{{- define "postconfirm.selectorLabels" -}}
app.kubernetes.io/name: {{ include "postconfirm.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Create the name of the service account to use
*/}}
{{- define "postconfirm.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "postconfirm.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/*
The Logstash servers filebeat sends to, as YAML: {destinations: [...]}.
Use it as (include "postconfirm.filebeatDestinations" . | fromYaml).destinations.

Each entry of .Values.filebeat.destinations gets its own filebeat sidecar,
so every destination receives every log line. When the list is empty, the
older single-server values (logstashHost, logstashPort, tlsCA) make one
destination named "logstash", rendered as before.

Fills in the defaults (port 5044, ssl.verificationMode full) and fails the
render on a missing or repeated name or a missing host.
*/}}
{{- define "postconfirm.filebeatDestinations" -}}
{{- $fb := .Values.filebeat -}}
{{- $in := $fb.destinations | default list -}}
{{- if not $in -}}
{{- $ssl := dict "enabled" false -}}
{{- if $fb.tlsCA -}}
{{- /* the old values verified the CA but not the hostname */ -}}
{{- $ssl = dict "enabled" true "verificationMode" "certificate" "ca" $fb.tlsCA -}}
{{- end -}}
{{- $in = list (dict "name" "logstash" "host" $fb.logstashHost "port" $fb.logstashPort "ssl" $ssl) -}}
{{- end -}}
{{- $out := list -}}
{{- $seen := dict -}}
{{- range $i, $d := $in -}}
{{- $name := required (printf "filebeat.destinations[%d].name is required" $i) $d.name | toString -}}
{{- /* names the sidecar (filebeat-<name>) and its volumes (filebeat-<name>-tls), which must be DNS labels */ -}}
{{- if not (regexMatch "^[a-z0-9]([-a-z0-9]{0,38}[a-z0-9])?$" $name) -}}
{{- fail (printf "filebeat.destinations[%d].name %q must be lowercase letters, digits and '-', at most 40 characters" $i $name) -}}
{{- end -}}
{{- if hasKey $seen $name -}}
{{- fail (printf "filebeat.destinations: the name %q is used twice" $name) -}}
{{- end -}}
{{- $_ := set $seen $name true -}}
{{- $host := required (printf "filebeat.destinations[%d] (%s): host is required" $i $name) $d.host -}}
{{- $ssl := deepCopy ($d.ssl | default dict) -}}
{{- $_ := set $ssl "enabled" (eq (toString (default false $ssl.enabled)) "true") -}}
{{- if not $ssl.verificationMode -}}{{- $_ := set $ssl "verificationMode" "full" -}}{{- end -}}
{{- if not (has $ssl.verificationMode (list "full" "strict" "certificate" "none")) -}}
{{- fail (printf "filebeat.destinations[%d] (%s): ssl.verificationMode must be full, strict, certificate or none" $i $name) -}}
{{- end -}}
{{- if and $ssl.existingSecret (not $ssl.enabled) -}}
{{- fail (printf "filebeat.destinations[%d] (%s): ssl.existingSecret needs ssl.enabled: true" $i $name) -}}
{{- end -}}
{{- $o := dict "name" $name "host" $host "port" ($d.port | default 5044) "ssl" $ssl -}}
{{- $out = append $out $o -}}
{{- end -}}
{{- toYaml (dict "destinations" $out) -}}
{{- end -}}

{{/*
The filebeat inputs, the same for every destination
*/}}
{{- define "postconfirm.filebeatInputs" -}}
filebeat.inputs:
- type: filestream
  tags:
    {{- with .Values.filebeat.logstashTags }}
    {{- toYaml . | nindent 4 }}
    {{- end }}
  id: postconfirm
  enabled: true
  paths:
    {{- with .Values.filebeat.filePaths }}
    {{- toYaml . | nindent 4 }}
    {{- end }}
  # Lines that don't start with a timestamp (e.g. tracebacks) belong
  # to the previous entry
  parsers:
  - multiline:
      type: pattern
      pattern: '^[A-Z][a-z]{2} \d{2} \d{2}:\d{2}:\d{2} '
      negate: true
      match: after
  processors:
  - add_fields:
      target: ''
      fields:
        hostname: "{{ .Values.filebeat.loggingHostname }}"
{{- end }}
