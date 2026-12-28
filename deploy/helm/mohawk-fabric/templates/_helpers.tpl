{{- define "mohawk-fabric.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "mohawk-fabric.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name (include "mohawk-fabric.name" .) | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}

{{- define "mohawk-fabric.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "mohawk-fabric.labels" -}}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ include "mohawk-fabric.chart" . }}
app.kubernetes.io/part-of: mohawk-fabric
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}

{{- define "mohawk-fabric.control-plane-labels" -}}
{{ include "mohawk-fabric.labels" . }}
app.kubernetes.io/name: mohawk-control-plane
app.kubernetes.io/component: control-plane
app.kubernetes.io/version: {{ .Values.controlPlane.image.tag | quote }}
{{- end }}

{{- define "mohawk-fabric.worker-labels" -}}
{{ include "mohawk-fabric.labels" . }}
app.kubernetes.io/name: mohawk-worker
app.kubernetes.io/component: worker
app.kubernetes.io/version: {{ .Values.workers.image.tag | quote }}
role: worker
{{- end }}

{{- define "mohawk-fabric.service-account-name" -}}
{{- if .Values.serviceAccount.create }}
{{- default (printf "%s-control-plane" (include "mohawk-fabric.fullname" .)) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}