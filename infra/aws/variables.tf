variable "region" {
  type    = string
  default = "us-east-2"
}

variable "image_tag" {
  description = "Tag of the harbor-mcp image in ECR to run (CI passes the git commit SHA)"
  type        = string
}

variable "token_version" {
  description = "Bump to generate and store a new MCP bearer token"
  type        = number
  default     = 1
}

variable "read_token_version" {
  description = "Bump to generate and store a new read-only MCP bearer token"
  type        = number
  default     = 1
}
