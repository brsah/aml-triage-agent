resource "azurerm_container_app_environment" "main" {
  name                           = "cae-${local.prefix}"
  location                       = azurerm_resource_group.main.location
  resource_group_name            = azurerm_resource_group.main.name
  log_analytics_workspace_id     = azurerm_log_analytics_workspace.main.id
  infrastructure_subnet_id       = azurerm_subnet.apps.id
  internal_load_balancer_enabled = false
  zone_redundancy_enabled        = local.prod
  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }
  tags = local.tags
}

resource "azurerm_container_app_environment_storage" "rabbitmq" {
  count                        = var.external_rabbitmq_url == "" ? 1 : 0
  name                         = "rabbitmq"
  container_app_environment_id = azurerm_container_app_environment.main.id
  account_name                 = azurerm_storage_account.main.name
  share_name                   = azurerm_storage_share.rabbitmq[0].name
  access_key                   = azurerm_storage_account.main.primary_access_key
  access_mode                  = "ReadWrite"
}

locals {
  identity_id = azurerm_user_assigned_identity.apps.id
  kv_secrets = merge(
    { for k in ["database-url", "jwt-secret", "redis-url", "rabbitmq-url"] : k => azurerm_key_vault_secret.app[k].versionless_id },
    var.llm_api_key_secret_name == "" ? {} : { "llm-api-key" = "${azurerm_key_vault.main.vault_uri}secrets/${var.llm_api_key_secret_name}" },
  )
  backend_env = {
    ARGUS_ENVIRONMENT             = "production"
    ARGUS_DISPATCH_MODE           = "rabbitmq"
    ARGUS_LLM_PROVIDER            = var.llm_provider
    ARGUS_AZURE_OPENAI_ENDPOINT   = var.azure_openai_endpoint
    ARGUS_AZURE_OPENAI_DEPLOYMENT = var.azure_openai_deployment
    ARGUS_TRUST_FORWARDED_FOR     = "true"
    ARGUS_CORS_ORIGINS            = jsonencode(["https://${var.app_hostname}"])
    ARGUS_JSON_LOGS               = "true"
    HF_HUB_OFFLINE                = "1" # BGE model is baked into the image
  }
  backend_secret_env = merge(
    {
      ARGUS_DATABASE_URL = "database-url"
      ARGUS_JWT_SECRET   = "jwt-secret"
      ARGUS_REDIS_URL    = "redis-url"
      ARGUS_RABBITMQ_URL = "rabbitmq-url"
    },
    var.llm_api_key_secret_name == "" ? {} : {
      (var.llm_provider == "azure_openai" ? "ARGUS_AZURE_OPENAI_API_KEY" : "ARGUS_OPENAI_API_KEY") = "llm-api-key"
    },
  )
}

# --- backend apps (API, worker) share the image, identity, and secret wiring ---

resource "azurerm_container_app" "backend" {
  for_each = {
    api    = { cpu = 1.0, memory = "2Gi", min = 2, max = var.api_max_replicas, command = null }
    worker = { cpu = 2.0, memory = "4Gi", min = 1, max = var.worker_max_replicas, command = ["argus", "worker"] }
  }
  name                         = "ca-${local.prefix}-${each.key}"
  container_app_environment_id = azurerm_container_app_environment.main.id
  resource_group_name          = azurerm_resource_group.main.name
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [local.identity_id]
  }

  registry {
    server   = azurerm_container_registry.main.login_server
    identity = local.identity_id
  }

  dynamic "secret" {
    for_each = local.kv_secrets
    content {
      name                = secret.key
      key_vault_secret_id = secret.value
      identity            = local.identity_id
    }
  }

  dynamic "ingress" {
    for_each = each.key == "api" ? [1] : []
    content {
      external_enabled           = true
      target_port                = 8000
      transport                  = "http"
      allow_insecure_connections = false
      traffic_weight {
        latest_revision = true
        percentage      = 100
      }
    }
  }

  template {
    min_replicas = each.value.min
    max_replicas = each.value.max

    container {
      name    = each.key
      image   = var.backend_image
      cpu     = each.value.cpu
      memory  = each.value.memory
      command = each.value.command

      dynamic "env" {
        for_each = local.backend_env
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.backend_secret_env
        content {
          name        = env.key
          secret_name = env.value
        }
      }

      dynamic "liveness_probe" {
        for_each = each.key == "api" ? [1] : []
        content {
          transport = "HTTP"
          port      = 8000
          path      = "/health"
        }
      }
      dynamic "readiness_probe" {
        for_each = each.key == "api" ? [1] : []
        content {
          transport = "HTTP"
          port      = 8000
          path      = "/health/ready"
        }
      }
    }

    dynamic "http_scale_rule" {
      for_each = each.key == "api" ? [1] : []
      content {
        name                = "http-concurrency"
        concurrent_requests = "50"
      }
    }

    # KEDA: scale workers on investigation queue depth.
    dynamic "custom_scale_rule" {
      for_each = each.key == "worker" ? [1] : []
      content {
        name             = "rabbitmq-queue"
        custom_rule_type = "rabbitmq"
        metadata = {
          queueName = "argus.investigations"
          mode      = "QueueLength"
          value     = "5"
          protocol  = "amqp"
        }
        authentication {
          secret_name       = "rabbitmq-url"
          trigger_parameter = "host"
        }
      }
    }
  }

  depends_on = [azurerm_role_assignment.kv_apps, azurerm_role_assignment.acr_pull]
}

resource "azurerm_container_app" "frontend" {
  name                         = "ca-${local.prefix}-web"
  container_app_environment_id = azurerm_container_app_environment.main.id
  resource_group_name          = azurerm_resource_group.main.name
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [local.identity_id]
  }

  registry {
    server   = azurerm_container_registry.main.login_server
    identity = local.identity_id
  }

  ingress {
    external_enabled           = true
    target_port                = 8080
    allow_insecure_connections = false
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = 2
    max_replicas = 5
    container {
      name   = "frontend"
      image  = var.frontend_image
      cpu    = 0.25
      memory = "0.5Gi"
      env {
        name  = "API_ORIGIN"
        value = "https://${azurerm_container_app.backend["api"].ingress[0].fqdn}"
      }
      liveness_probe {
        transport = "HTTP"
        port      = 8080
        path      = "/healthz"
      }
    }
  }

  depends_on = [azurerm_role_assignment.acr_pull]
}

# --- self-hosted RabbitMQ (only when no managed broker URL is supplied) ---

resource "azurerm_container_app" "rabbitmq" {
  count                        = var.external_rabbitmq_url == "" ? 1 : 0
  name                         = "rabbitmq"
  container_app_environment_id = azurerm_container_app_environment.main.id
  resource_group_name          = azurerm_resource_group.main.name
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [local.identity_id]
  }

  secret {
    name                = "rabbitmq-pw"
    key_vault_secret_id = azurerm_key_vault_secret.app["rabbitmq-pw"].versionless_id
    identity            = local.identity_id
  }

  ingress {
    external_enabled = false
    target_port      = 5672
    exposed_port     = 5672
    transport        = "tcp"
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = 1
    max_replicas = 1
    container {
      name   = "rabbitmq"
      image  = "docker.io/library/rabbitmq:4-alpine"
      cpu    = 1.0
      memory = "2Gi"
      env {
        name  = "RABBITMQ_DEFAULT_USER"
        value = "argus"
      }
      env {
        name        = "RABBITMQ_DEFAULT_PASS"
        secret_name = "rabbitmq-pw"
      }
      volume_mounts {
        name = "data"
        path = "/var/lib/rabbitmq"
      }
    }
    volume {
      name         = "data"
      storage_type = "AzureFile"
      storage_name = azurerm_container_app_environment_storage.rabbitmq[0].name
    }
  }

  depends_on = [azurerm_role_assignment.kv_apps]
}

# --- one-shot migration job (run by the deploy workflow before rolling the apps) ---

resource "azurerm_container_app_job" "migrate" {
  name                         = "caj-${local.prefix}-migrate"
  location                     = azurerm_resource_group.main.location
  resource_group_name          = azurerm_resource_group.main.name
  container_app_environment_id = azurerm_container_app_environment.main.id
  workload_profile_name        = "Consumption"
  replica_timeout_in_seconds   = 1800
  replica_retry_limit          = 1
  tags                         = local.tags

  manual_trigger_config {
    parallelism              = 1
    replica_completion_count = 1
  }

  identity {
    type         = "UserAssigned"
    identity_ids = [local.identity_id]
  }

  registry {
    server   = azurerm_container_registry.main.login_server
    identity = local.identity_id
  }

  secret {
    name                = "database-url"
    key_vault_secret_id = azurerm_key_vault_secret.app["database-url"].versionless_id
    identity            = local.identity_id
  }

  template {
    container {
      name    = "migrate"
      image   = var.backend_image
      cpu     = 0.5
      memory  = "1Gi"
      command = ["argus", "db-upgrade"]
      env {
        name        = "ARGUS_DATABASE_URL"
        secret_name = "database-url"
      }
      env {
        name  = "ARGUS_ENVIRONMENT"
        value = "production"
      }
    }
  }

  depends_on = [azurerm_role_assignment.kv_apps, azurerm_role_assignment.acr_pull]
}
