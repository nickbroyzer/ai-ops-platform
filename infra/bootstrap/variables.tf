variable "region" {
  type    = string
  default = "us-east-2"
}

variable "github_sub_prefix" {
  description = <<-EOT
    Prefix of the OIDC token's sub claim for this repo. GitHub sends the immutable-ID form
    (repo:<owner>@<owner id>/<repo>@<repo id>), so a renamed or re-created repo cannot take over the role.
    Check with: gh api repos/<owner>/<repo>/actions/oidc/customization/sub
  EOT
  type        = string
  default     = "repo:nickbroyzer@260501289/ai-ops-platform@1502848247"
}

variable "budget_email" {
  description = "Where budget alerts go. Passed at apply time so it is not written into the repo."
  type        = string
  sensitive   = true
}
