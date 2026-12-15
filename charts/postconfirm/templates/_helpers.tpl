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
destination named "logstash", rendered as before. With no logstashHost
either there are none, and filebeat is not deployed (see filebeatOn).

Fills in the defaults (port 5044, ssl.verificationMode full) and fails the
render on a missing or repeated name or a missing host.
*/}}
{{- define "postconfirm.filebeatDestinations" -}}
{{- $fb := .Values.filebeat -}}
{{- $in := $fb.destinations | default list -}}
{{- if and (not $in) $fb.logstashHost -}}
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
"true" when the filebeat sidecars are deployed: filebeat.enabled, and at
least one destination (filebeat.destinations, or the older logstashHost).
Empty otherwise, so leaving out the Logstash host turns filebeat off while
its tags, loggingHostname and filePaths still serve vector.
*/}}
{{- define "postconfirm.filebeatOn" -}}
{{- if and .Values.filebeat.enabled (include "postconfirm.filebeatDestinations" . | fromYaml).destinations -}}true{{- end -}}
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

{{/*
The Logstash http inputs vector sends to, as YAML: {destinations: [...]}.
Use it as (include "postconfirm.vectorDestinations" . | fromYaml).destinations.

One vector sidecar sends to every destination, each through its own memory
buffer. When a buffer is full, bufferWhenFull decides: block (the default)
stops reading, which holds back every destination; drop_newest drops that
destination's new lines and lets the others carry on.

Fills in the defaults (port 8443, path /, ssl.verificationMode full, a
buffer of 10000 lines that blocks when full) and fails the render on a
missing or repeated name, a missing host, an unknown bufferWhenFull, or
the old bufferMaxBytes setting.
*/}}
{{- define "postconfirm.vectorDestinations" -}}
{{- $out := list -}}
{{- $seen := dict -}}
{{- range $i, $d := .Values.vector.destinations | default list -}}
{{- $name := required (printf "vector.destinations[%d].name is required" $i) $d.name | toString -}}
{{- /* names the vector sink and the volume vector-<name>-tls, which must be a DNS label */ -}}
{{- if not (regexMatch "^[a-z0-9]([-a-z0-9]{0,38}[a-z0-9])?$" $name) -}}
{{- fail (printf "vector.destinations[%d].name %q must be lowercase letters, digits and '-', at most 40 characters" $i $name) -}}
{{- end -}}
{{- if hasKey $seen $name -}}
{{- fail (printf "vector.destinations: the name %q is used twice" $name) -}}
{{- end -}}
{{- $_ := set $seen $name true -}}
{{- $host := required (printf "vector.destinations[%d] (%s): host is required" $i $name) $d.host -}}
{{- $ssl := deepCopy ($d.ssl | default dict) -}}
{{- $_ := set $ssl "enabled" (eq (toString (default false $ssl.enabled)) "true") -}}
{{- if not $ssl.verificationMode -}}{{- $_ := set $ssl "verificationMode" "full" -}}{{- end -}}
{{- if not (has $ssl.verificationMode (list "full" "strict" "certificate" "none")) -}}
{{- fail (printf "vector.destinations[%d] (%s): ssl.verificationMode must be full, strict, certificate or none" $i $name) -}}
{{- end -}}
{{- if and $ssl.existingSecret (not $ssl.enabled) -}}
{{- fail (printf "vector.destinations[%d] (%s): ssl.existingSecret needs ssl.enabled: true" $i $name) -}}
{{- end -}}
{{- if hasKey $d "bufferMaxBytes" -}}
{{- fail (printf "vector.destinations[%d] (%s): bufferMaxBytes is gone: the buffer is in memory now, sized in lines by bufferMaxEvents" $i $name) -}}
{{- end -}}
{{- $buffer := int64 ($d.bufferMaxEvents | default 10000) -}}
{{- $whenFull := $d.bufferWhenFull | default "block" | toString -}}
{{- if not (has $whenFull (list "block" "drop_newest")) -}}
{{- fail (printf "vector.destinations[%d] (%s): bufferWhenFull must be block or drop_newest" $i $name) -}}
{{- end -}}
{{- $path := $d.path | default "/" | toString -}}
{{- if not (hasPrefix "/" $path) -}}{{- $path = printf "/%s" $path -}}{{- end -}}
{{- $o := dict "name" $name "host" $host "port" ($d.port | default 8443) "path" $path "ssl" $ssl "bufferMaxEvents" $buffer "bufferWhenFull" $whenFull -}}
{{- $out = append $out $o -}}
{{- end -}}
{{- if not $out -}}
{{- fail "vector.enabled needs at least one entry in vector.destinations" -}}
{{- end -}}
{{- toYaml (dict "destinations" $out) -}}
{{- end -}}

{{/*
vector.yaml: read vector.filePaths and send each line to every
destination's Logstash http input, shaped like a filebeat event (tags,
hostname, host.name, log.file.path, log.offset, event.original), so the
Logstash pipeline treats both alike. log.offset is where the line starts in
its file, as in filebeat, so Logstash gives a line the same document_id
whichever of the two sent it.
*/}}
{{- define "postconfirm.vectorConfig" -}}
{{- $v := .Values.vector -}}
{{- if not $v.filePaths -}}
{{- fail "vector.filePaths needs at least one path" -}}
{{- end -}}
# an emptyDir, which lasts as long as the pod, as the logs do
data_dir: /var/lib/vector
# a file's checkpoint (how far it has been sent) moves on only once every
# destination has accepted its lines, so lines still in a memory buffer when
# vector stops are read again when it starts
acknowledgements:
  enabled: true
api:
  enabled: false
sources:
  files:
    type: file
    include: {{ toJson $v.filePaths }}
    # as filebeat: a file seen for the first time is read from its start
    read_from: beginning
    # finish a rotated file before reading the newer one, so lines go out in
    # the order they were written
    oldest_first: true
    # a file is known by a checksum of its first line, so a renamed
    # (rotated) file is read on from where it had got to
    fingerprint:
      strategy: checksum
    offset_key: offset
    # filebeat sends lines of up to 10 MiB; vector drops longer lines than its
    # default of 100 KiB
    max_line_bytes: 10485760
    # let go of a rotated file 5 minutes after it stops matching the paths
    rotate_wait_secs: 300
transforms:
  filebeat_shape:
    type: remap
    inputs: [ files ]
    source: |
      h = string(.host) ?? ""
      ."@timestamp" = .timestamp
      .event = { "original": .message }
      .host = { "name": h }
      .agent = { "type": "vector", "name": h }
      .input = { "type": "file" }
      .log = { "file": { "path": .file }, "offset": .offset }
      .tags = {{ toJson ($v.tags | default list) }}
      .hostname = {{ toJson (toString ($v.loggingHostname | default "")) }}
      del(.timestamp)
      del(.file)
      del(.offset)
      del(.source_type)
sinks:
  {{- range $d := (include "postconfirm.vectorDestinations" . | fromYaml).destinations }}
  {{ $d.name }}:
    type: http
    inputs: [ filebeat_shape ]
    uri: {{ ternary "https" "http" $d.ssl.enabled }}://{{ $d.host }}:{{ int $d.port }}{{ $d.path }}
    method: post
    # a JSON array of events: Logstash's http input makes each one an event
    encoding:
      codec: json
    compression: gzip
    healthcheck:
      enabled: false
    batch:
      max_events: 1000
      timeout_secs: 1
    request:
      # one request at a time, retried until it succeeds, so the lines of a
      # postfix queue id reach Logstash in order
      concurrency: 1
    # in memory: a disk buffer (vector 0.63.0) was seen to hold lines without
    # ever sending them. The acknowledgements above make up for losing the
    # disk copy: unsent lines are read from the file again after a restart.
    buffer:
      type: memory
      max_events: {{ int64 $d.bufferMaxEvents }}
      # block: stop reading until this destination catches up, which holds
      # back the others; drop_newest: drop its new lines, the others carry on
      when_full: {{ $d.bufferWhenFull }}
    {{- if $d.ssl.enabled }}
    tls:
      {{- if $d.ssl.ca }}
      ca_file: /etc/vector/ca/{{ $d.name }}.pem
      {{- end }}
      verify_certificate: {{ ne $d.ssl.verificationMode "none" }}
      verify_hostname: {{ has $d.ssl.verificationMode (list "full" "strict") }}
      {{- if $d.ssl.existingSecret }}
      crt_file: /etc/vector/tls/{{ $d.name }}/tls.crt
      key_file: /etc/vector/tls/{{ $d.name }}/tls.key
      {{- end }}
    {{- end }}
  {{- end }}
{{- end }}
