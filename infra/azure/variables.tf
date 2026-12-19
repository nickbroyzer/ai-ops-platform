variable "subscription_id" {
  type    = string
  default = "a4d8ecb7-fab1-4a0d-b168-6989a8fbb0dd"
}

variable "image" {
  description = "Full reference of the harbor-mcp image to run, e.g. ghcr.io/nickbroyzer/harbor-mcp:<git sha> (CI passes it)"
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
