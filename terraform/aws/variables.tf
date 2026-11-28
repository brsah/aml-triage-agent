variable "region" {
  type    = string
  default = "us-east-1"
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

variable "vpc_cidr" {
  type    = string
  default = "10.40.0.0/16"
}

variable "app_domain" {
  description = "Hostname of the dashboard, e.g. argus.example-bank.com"
  type        = string
}

variable "api_domain" {
  description = "Hostname of the API, e.g. api.argus.example-bank.com"
  type        = string
}

variable "certificate_arn" {
  description = "ACM certificate covering app_domain and api_domain"
  type        = string
}

variable "backend_image" {
  description = "Backend image (ECR URI with immutable tag or digest)"
  type        = string
}

variable "frontend_image" {
  description = "Frontend image (ECR URI with immutable tag or digest)"
  type        = string
}

variable "llm_provider" {
  description = "ollama | openai | azure_openai (Fargate has no GPUs, so a hosted LLM is the default)"
  type        = string
  default     = "openai"
}

variable "llm_api_key_secret_arn" {
  description = "Existing Secrets Manager secret holding the hosted-LLM API key (set out of band)"
  type        = string
  default     = ""
}

variable "db_instance_class" {
  type    = string
  default = "db.r6g.large"
}

variable "db_allocated_storage" {
  type    = number
  default = 100
}

variable "redis_node_type" {
  type    = string
  default = "cache.r7g.large"
}

variable "mq_instance_type" {
  type    = string
  default = "mq.m5.large"
}

variable "api_min_tasks" {
  type    = number
  default = 2
}

variable "api_max_tasks" {
  type    = number
  default = 12
}

variable "worker_min_tasks" {
  type    = number
  default = 2
}

variable "worker_max_tasks" {
  type    = number
  default = 20
}

variable "log_retention_days" {
  type    = number
  default = 365
}

variable "otel_endpoint" {
  description = "OTLP/HTTP collector (e.g. an ADOT collector service); empty disables tracing. Must be inside the VPC or HTTPS on 443 (task egress)"
  type        = string
  default     = ""
}
