variable "region" {
  type    = string
  default = "us-ashburn-1"
}

variable "tenancy_ocid" {
  type = string
}

variable "compartment_ocid" {
  type = string
}

variable "environment" {
  type    = string
  default = "prod"
  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "environment must be dev, staging, or prod"
  }
}

variable "name" {
  type    = string
  default = "argus"
}

variable "vcn_cidr" {
  type    = string
  default = "10.60.0.0/16"
}

variable "kubernetes_version" {
  type    = string
  default = "v1.31.1"
}

variable "node_shape" {
  type    = string
  default = "VM.Standard.E5.Flex"
}

variable "node_ocpus" {
  type    = number
  default = 4
}

variable "node_memory_gbs" {
  type    = number
  default = 32
}

variable "node_count" {
  type    = number
  default = 3
}

variable "psql_shape" {
  type    = string
  default = "PostgreSQL.VM.Standard.E5.Flex"
}

variable "psql_ocpus" {
  type    = number
  default = 2
}

variable "psql_memory_gbs" {
  type    = number
  default = 32
}

variable "redis_memory_gbs" {
  type    = number
  default = 8
}

variable "backend_image" {
  description = "Backend image in OCIR, e.g. <region>.ocir.io/<namespace>/argus-backend:<sha>"
  type        = string
}

variable "frontend_image" {
  type = string
}

variable "app_host" {
  type = string
}

variable "api_host" {
  type = string
}

variable "llm_provider" {
  type    = string
  default = "openai"
}

variable "llm_api_key" {
  description = "Hosted-LLM API key (pass via TF_VAR_llm_api_key from the CI secret store)"
  type        = string
  default     = ""
  sensitive   = true
}

variable "admin_cidrs" {
  description = "CIDRs allowed to reach the Kubernetes API endpoint"
  type        = list(string)
  default     = []
}

variable "deploy_app" {
  description = "Install the Helm release (set false for the first apply if kubeconfig auth is not ready)"
  type        = bool
  default     = true
}
