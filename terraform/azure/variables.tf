variable "location" {
  type    = string
  default = "eastus2"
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

variable "vnet_cidr" {
  type    = string
  default = "10.50.0.0/16"
}

variable "backend_image" {
  description = "Backend image in the ACR created here, e.g. <acr>.azurecr.io/argus-backend:<sha>"
  type        = string
}

variable "frontend_image" {
  type = string
}

variable "app_hostname" {
  description = "Public hostname of the dashboard (CORS origin), e.g. argus.example-bank.com"
  type        = string
}

variable "llm_provider" {
  type    = string
  default = "azure_openai"
}

variable "azure_openai_endpoint" {
  type    = string
  default = ""
}

variable "azure_openai_deployment" {
  type    = string
  default = ""
}

variable "llm_api_key_secret_name" {
  description = "Name of a Key Vault secret (set out of band) holding the LLM API key; empty = none"
  type        = string
  default     = ""
}

variable "external_rabbitmq_url" {
  description = "amqps:// URL of a managed RabbitMQ (e.g. CloudAMQP on Azure). Empty = run RabbitMQ as a Container App (single replica; acceptable for dev/staging only)."
  type        = string
  default     = ""
  sensitive   = true
}

variable "postgres_sku" {
  type    = string
  default = "GP_Standard_D4ds_v5"
}

variable "postgres_storage_mb" {
  type    = number
  default = 131072
}

variable "redis_sku" {
  type    = string
  default = "Standard"
}

variable "redis_capacity" {
  type    = number
  default = 1
}

variable "kv_allowed_ips" {
  description = "CIDRs allowed through the Key Vault firewall (the deployment runner)"
  type        = list(string)
  default     = []
}

variable "api_max_replicas" {
  type    = number
  default = 10
}

variable "worker_max_replicas" {
  type    = number
  default = 20
}

variable "log_retention_days" {
  type    = number
  default = 365
}
