variable "region" {
  type    = string
  default = "us-east-2"
}

variable "github_repo" {
  description = "owner/name of the repository whose main-branch workflows may deploy"
  type        = string
  default     = "nickbroyzer/ai-ops-platform"
}

variable "budget_email" {
  description = "Where budget alerts go. Passed at apply time so it is not written into the repo."
  type        = string
  sensitive   = true
}
