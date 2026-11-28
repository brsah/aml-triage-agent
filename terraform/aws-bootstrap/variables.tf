variable "region" {
  description = "Region for the state bucket, lock table and ECR (use the same region as terraform/aws)"
  type        = string
  default     = "us-east-1"
}

variable "name" {
  description = "Name prefix for the bootstrap resources"
  type        = string
  default     = "argus"
}

variable "github_repository" {
  description = "GitHub repository allowed to deploy, as owner/name"
  type        = string
  validation {
    condition     = can(regex("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", var.github_repository))
    error_message = "github_repository must look like owner/name"
  }
}

variable "github_environments" {
  description = "GitHub environments whose deploy jobs may assume the role"
  type        = list(string)
  default     = ["staging", "prod"]
}

variable "create_oidc_provider" {
  description = "false if the account already has the token.actions.githubusercontent.com provider"
  type        = bool
  default     = true
}

variable "deploy_policy_arns" {
  description = <<-EOT
    Policies for the deploy role. terraform/aws creates VPCs, RDS, IAM roles, KMS keys, WAF and
    more, so the default is AdministratorAccess; replace it with a scoped policy once the stack
    is stable.
  EOT
  type        = list(string)
  default     = ["arn:aws:iam::aws:policy/AdministratorAccess"]
}

variable "ecr_keep_images" {
  description = "Images kept per ECR repository (older ones expire)"
  type        = number
  default     = 100
}
