variable "roles" {
  description = "Roles to create: name => {description, subjects (exact GitHub OIDC sub values), policy_json, max_session_duration}."
  type = map(object({
    description          = string
    subjects             = list(string)
    policy_json          = string
    max_session_duration = optional(number, 3600)
  }))

  validation {
    condition = alltrue(flatten([
      for role in values(var.roles) : [for s in role.subjects : length(regexall("\\*", s)) == 0 && can(regex("^repo:[^/]+/[^:]+:(environment|ref|pull_request)", s))]
    ]))
    error_message = "Subjects must be exact 'repo:<owner>/<repo>:environment:<name>' (or :ref:/:pull_request) values without wildcards."
  }
}

variable "permissions_boundary_arn" {
  description = "Optional permissions boundary for every CI role."
  type        = string
  default     = null
}

variable "tags" {
  description = "Tags for all resources."
  type        = map(string)
  default     = {}
}
