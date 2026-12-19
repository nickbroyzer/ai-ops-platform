{{- define "harbor-mcp.fullname" -}}
{{- printf "%s" .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "harbor-mcp.labels" -}}
app.kubernetes.io/name: harbor-mcp
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "harbor-mcp.selectorLabels" -}}
app.kubernetes.io/name: harbor-mcp
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "harbor-mcp.secretName" -}}
{{- if .Values.auth.existingSecret -}}
{{- .Values.auth.existingSecret -}}
{{- else -}}
{{- printf "%s-token" (include "harbor-mcp.fullname" .) -}}
{{- end -}}
{{- end -}}
