variable "subscription_id" {
  description = "Azure subscription that holds everything (the free account's \"Azure subscription 1\")"
  type        = string
  default     = "a4d8ecb7-fab1-4a0d-b168-6989a8fbb0dd"
}

variable "location" {
  type    = string
  default = "eastus2"
}

variable "github_sub_prefix" {
  description = <<-EOT
    Prefix of the OIDC token's sub claim for this repo. GitHub sends the immutable-ID form
    (repo:<owner>@<owner id>/<repo>@<repo id>), see D16. Same value the AWS bootstrap stack uses.
  EOT
  type        = string
  default     = "repo:nickbroyzer@260501289/ai-ops-platform@1502848247"
}

