{{/*
Expand the name of the chart.
*/}}
{{- define "custom-deployment.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
We truncate at 63 chars because some Kubernetes name fields are limited to this (by the DNS naming spec).
If release name contains chart name it will be used as a full name.
*/}}
{{- define "custom-deployment.fullname" -}}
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

{{- define "custom-deployment.integer" -}}
{{- $value := index . 0 }}
{{- if or (kindIs "int" $value) (kindIs "int64" $value) (and (kindIs "float64" $value) (eq $value (floor $value))) (and (kindIs "string" $value) (regexMatch "^-?[0-9]+$" $value)) }}
{{- int64 $value }}
{{- else }}
{{- fail (printf "%s must be an integer" (index . 1)) }}
{{- end }}
{{- end }}

{{- define "custom-deployment.dockerconfig-secret-name" -}}
{{- printf "%s-dockerconfig" (include "custom-deployment.fullname" .) | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create chart name and version as used by the chart label.
*/}}
{{- define "custom-deployment.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "custom-deployment.labels" -}}
application: {{ .Values.labels.application | quote }}
helm.sh/chart: {{ include "custom-deployment.chart" . }}
{{- if .Values.apolo_app_id }}
platform.apolo.us/app-id: {{ .Values.apolo_app_id | quote }}
{{- end }}
{{ include "custom-deployment.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels
*/}}
{{- define "custom-deployment.selectorLabels" -}}
app.kubernetes.io/name: {{ include "custom-deployment.name" . | quote }}
app.kubernetes.io/instance: {{ .Release.Name | quote }}
{{- end }}


{{/*
Pod-specific labels
*/}}
{{- define "custom-deployment.apoloPodLabels" -}}
platform.apolo.us/preset: {{ .Values.preset_name | quote }}
platform.apolo.us/component: app
{{- end }}

{{- define "custom-deployment.storageAnnotations" -}}
{{- if .Values.storageMounts }}
platform.apolo.us/inject-storage: {{ .Values.storageMounts | toJson | quote }}
{{- end }}
{{- end }}


{{- define "extra-deployment.fullname" -}}
{{- if .Values.extraDeployment.nameOverride }}
{{- .Values.extraDeployment.nameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-extra-deploy-%s" .Release.Name .Chart.Name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
