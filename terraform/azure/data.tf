# --- Key Vault (RBAC, purge protection, firewall + private endpoint) ---

resource "azurerm_key_vault" "main" {
  name                          = "kv-${substr(local.compact, 0, 16)}"
  location                      = azurerm_resource_group.main.location
  resource_group_name           = azurerm_resource_group.main.name
  tenant_id                     = data.azurerm_client_config.current.tenant_id
  sku_name                      = "premium"
  rbac_authorization_enabled    = true
  purge_protection_enabled      = true
  soft_delete_retention_days    = 90
  public_network_access_enabled = length(var.kv_allowed_ips) > 0
  network_acls {
    default_action = "Deny"
    bypass         = "AzureServices"
    ip_rules       = var.kv_allowed_ips
  }
  tags = local.tags
}

resource "azurerm_role_assignment" "kv_deployer" {
  scope                = azurerm_key_vault.main.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = data.azurerm_client_config.current.object_id
}

resource "azurerm_role_assignment" "kv_apps" {
  scope                = azurerm_key_vault.main.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.apps.principal_id
}

resource "azurerm_private_endpoint" "vault" {
  name                = "pe-${local.prefix}-kv"
  location            = azurerm_resource_group.main.location
  resource_group_name = azurerm_resource_group.main.name
  subnet_id           = azurerm_subnet.endpoints.id
  private_service_connection {
    name                           = "kv"
    private_connection_resource_id = azurerm_key_vault.main.id
    subresource_names              = ["vault"]
    is_manual_connection           = false
  }
  private_dns_zone_group {
    name                 = "kv"
    private_dns_zone_ids = [azurerm_private_dns_zone.zones["vault"].id]
  }
  tags = local.tags
}

resource "random_password" "db" {
  length  = 40
  special = false
}

resource "random_password" "jwt" {
  length  = 64
  special = false
}

resource "random_password" "rabbitmq" {
  length  = 40
  special = false
}

# --- PostgreSQL Flexible Server 16 (private, TLS-only, pgvector allow-listed) ---

# Trivy reads the Single Server attribute names. Flexible Server enforces TLS 1.2 through
# ssl_min_protocol_version and throttling through connection_throttle.enable (set below).
#trivy:ignore:AZU-0026
#trivy:ignore:AVD-AZU-0026
#trivy:ignore:AZU-0021
#trivy:ignore:AVD-AZU-0021
resource "azurerm_postgresql_flexible_server" "main" {
  name                          = "psql-${local.prefix}"
  location                      = azurerm_resource_group.main.location
  resource_group_name           = azurerm_resource_group.main.name
  version                       = "16"
  sku_name                      = var.postgres_sku
  storage_mb                    = var.postgres_storage_mb
  auto_grow_enabled             = true
  delegated_subnet_id           = azurerm_subnet.postgres.id
  private_dns_zone_id           = azurerm_private_dns_zone.zones["postgres"].id
  public_network_access_enabled = false
  administrator_login           = "argus"
  administrator_password        = random_password.db.result
  backup_retention_days         = 35
  geo_redundant_backup_enabled  = local.prod
  zone                          = "1"
  dynamic "high_availability" {
    for_each = local.prod ? [1] : []
    content {
      mode                      = "ZoneRedundant"
      standby_availability_zone = "2"
    }
  }
  maintenance_window {
    day_of_week  = 0
    start_hour   = 4
    start_minute = 0
  }
  tags       = local.tags
  depends_on = [azurerm_private_dns_zone_virtual_network_link.zones]
  lifecycle {
    prevent_destroy = false
    ignore_changes  = [zone, high_availability[0].standby_availability_zone]
  }
}

locals {
  # Security and logging parameters applied to the primary and to the replica.
  postgres_hardening = {
    "require_secure_transport"   = "on"
    "ssl_min_protocol_version"   = "TLSv1.2"
    "log_min_duration_statement" = "1000"
    "log_connections"            = "on"
    "log_checkpoints"            = "on"
    "connection_throttle.enable" = "on"
  }
}

resource "azurerm_postgresql_flexible_server_configuration" "settings" {
  for_each  = merge({ "azure.extensions" = "VECTOR" }, local.postgres_hardening)
  name      = each.key
  server_id = azurerm_postgresql_flexible_server.main.id
  value     = each.value
}

resource "azurerm_postgresql_flexible_server_database" "argus" {
  name      = "argus"
  server_id = azurerm_postgresql_flexible_server.main.id
  charset   = "UTF8"
  collation = "en_US.utf8"
}

# Read replica for reporting/analytics (SPEC Section 16).
# Trivy reads the Single Server attribute names. Flexible Server enforces TLS 1.2 through
# ssl_min_protocol_version and throttling through connection_throttle.enable (set below).
#trivy:ignore:AZU-0026
#trivy:ignore:AVD-AZU-0026
#trivy:ignore:AZU-0021
#trivy:ignore:AVD-AZU-0021
resource "azurerm_postgresql_flexible_server" "replica" {
  count                         = local.prod ? 1 : 0
  name                          = "psql-${local.prefix}-replica"
  location                      = azurerm_resource_group.main.location
  resource_group_name           = azurerm_resource_group.main.name
  create_mode                   = "Replica"
  source_server_id              = azurerm_postgresql_flexible_server.main.id
  version                       = "16"
  sku_name                      = var.postgres_sku
  storage_mb                    = var.postgres_storage_mb
  delegated_subnet_id           = azurerm_subnet.postgres.id
  private_dns_zone_id           = azurerm_private_dns_zone.zones["postgres"].id
  public_network_access_enabled = false
  zone                          = "3"
  tags                          = local.tags
}

resource "azurerm_postgresql_flexible_server_configuration" "replica" {
  for_each  = local.prod ? local.postgres_hardening : {}
  name      = each.key
  server_id = azurerm_postgresql_flexible_server.replica[0].id
  value     = each.value
}

# --- Azure Cache for Redis (TLS 1.2+, no public access) ---

resource "azurerm_redis_cache" "main" {
  name                          = "redis-${local.prefix}"
  location                      = azurerm_resource_group.main.location
  resource_group_name           = azurerm_resource_group.main.name
  capacity                      = var.redis_capacity
  family                        = var.redis_sku == "Premium" ? "P" : "C"
  sku_name                      = var.redis_sku
  non_ssl_port_enabled          = false
  minimum_tls_version           = "1.2"
  public_network_access_enabled = false
  redis_configuration {}
  tags = local.tags
}

resource "azurerm_private_endpoint" "redis" {
  name                = "pe-${local.prefix}-redis"
  location            = azurerm_resource_group.main.location
  resource_group_name = azurerm_resource_group.main.name
  subnet_id           = azurerm_subnet.endpoints.id
  private_service_connection {
    name                           = "redis"
    private_connection_resource_id = azurerm_redis_cache.main.id
    subresource_names              = ["redisCache"]
    is_manual_connection           = false
  }
  private_dns_zone_group {
    name                 = "redis"
    private_dns_zone_ids = [azurerm_private_dns_zone.zones["redis"].id]
  }
  tags = local.tags
}

# --- Storage: documents/artifacts (+ the RabbitMQ volume when self-hosted) ---
# Encrypted with a customer-managed Key Vault key (auto-rotated) on top of infrastructure
# encryption; blob and file access is logged to Log Analytics.

resource "azurerm_user_assigned_identity" "storage" {
  name                = "id-${local.prefix}-storage"
  location            = azurerm_resource_group.main.location
  resource_group_name = azurerm_resource_group.main.name
  tags                = local.tags
}

resource "azurerm_role_assignment" "kv_deployer_crypto" {
  scope                = azurerm_key_vault.main.id
  role_definition_name = "Key Vault Crypto Officer"
  principal_id         = data.azurerm_client_config.current.object_id
}

resource "azurerm_role_assignment" "kv_storage" {
  scope                = azurerm_key_vault.main.id
  role_definition_name = "Key Vault Crypto Service Encryption User"
  principal_id         = azurerm_user_assigned_identity.storage.principal_id
}

resource "azurerm_key_vault_key" "storage" {
  name            = "storage-cmk"
  key_vault_id    = azurerm_key_vault.main.id
  key_type        = "RSA-HSM"
  key_size        = 3072
  key_opts        = ["wrapKey", "unwrapKey"]
  expiration_date = timeadd("2026-01-01T00:00:00Z", "17520h")
  rotation_policy {
    automatic {
      time_before_expiry = "P30D"
    }
    expire_after         = "P2Y"
    notify_before_expiry = "P60D"
  }
  depends_on = [azurerm_role_assignment.kv_deployer_crypto]
  lifecycle {
    ignore_changes = [expiration_date]
  }
}

# Trivy's storage-logging check reads the classic queue logging setting; this account has no
# queues and logs blob and file access through diagnostic settings (below).
#trivy:ignore:AZU-0057
#trivy:ignore:AVD-AZU-0057
resource "azurerm_storage_account" "main" {
  name                              = "st${substr(local.compact, 0, 20)}"
  location                          = azurerm_resource_group.main.location
  resource_group_name               = azurerm_resource_group.main.name
  account_tier                      = "Standard"
  account_replication_type          = local.prod ? "GZRS" : "LRS"
  min_tls_version                   = "TLS1_2"
  https_traffic_only_enabled        = true
  allow_nested_items_to_be_public   = false
  shared_access_key_enabled         = true # Azure Files mounts in Container Apps need the key
  infrastructure_encryption_enabled = true
  blob_properties {
    versioning_enabled = true
    delete_retention_policy {
      days = 30
    }
  }
  network_rules {
    default_action             = "Deny"
    bypass                     = ["AzureServices"]
    virtual_network_subnet_ids = [azurerm_subnet.apps.id]
  }
  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.storage.id]
  }
  customer_managed_key {
    key_vault_key_id          = azurerm_key_vault_key.storage.versionless_id
    user_assigned_identity_id = azurerm_user_assigned_identity.storage.id
  }
  tags       = local.tags
  depends_on = [azurerm_role_assignment.kv_storage]
}

resource "azurerm_monitor_diagnostic_setting" "storage" {
  for_each                   = toset(["blobServices", "fileServices"])
  name                       = "diag-${each.key}"
  target_resource_id         = "${azurerm_storage_account.main.id}/${each.key}/default"
  log_analytics_workspace_id = azurerm_log_analytics_workspace.main.id
  enabled_log {
    category_group = "audit"
  }
}

resource "azurerm_storage_container" "artifacts" {
  name                  = "artifacts"
  storage_account_id    = azurerm_storage_account.main.id
  container_access_type = "private"
}

resource "azurerm_storage_share" "rabbitmq" {
  count              = var.external_rabbitmq_url == "" ? 1 : 0
  name               = "rabbitmq"
  storage_account_id = azurerm_storage_account.main.id
  quota              = 50
}

# --- Container registry (private, admin user off, pulled by managed identity) ---

resource "azurerm_container_registry" "main" {
  name                          = "acr${substr(local.compact, 0, 40)}"
  location                      = azurerm_resource_group.main.location
  resource_group_name           = azurerm_resource_group.main.name
  sku                           = "Premium"
  admin_enabled                 = false
  public_network_access_enabled = true # CI pushes from GitHub-hosted runners
  zone_redundancy_enabled       = local.prod
  tags                          = local.tags
}

resource "azurerm_role_assignment" "acr_pull" {
  scope                = azurerm_container_registry.main.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.apps.principal_id
}

# --- application secrets ---

locals {
  pg_host      = azurerm_postgresql_flexible_server.main.fqdn
  rabbitmq_url = var.external_rabbitmq_url != "" ? var.external_rabbitmq_url : "amqp://argus:${random_password.rabbitmq.result}@rabbitmq:5672/"
  secrets = {
    "database-url" = "postgresql+psycopg://argus:${random_password.db.result}@${local.pg_host}:5432/argus?sslmode=require"
    "jwt-secret"   = random_password.jwt.result
    "redis-url"    = "rediss://:${azurerm_redis_cache.main.primary_access_key}@${azurerm_redis_cache.main.hostname}:${azurerm_redis_cache.main.ssl_port}/0"
    "rabbitmq-url" = local.rabbitmq_url
    "rabbitmq-pw"  = random_password.rabbitmq.result
  }
}

resource "azurerm_key_vault_secret" "app" {
  for_each        = local.secrets
  name            = each.key
  value           = each.value
  key_vault_id    = azurerm_key_vault.main.id
  content_type    = "text/plain"
  expiration_date = timeadd("2026-01-01T00:00:00Z", "17520h") # rotate at least every 2 years
  depends_on      = [azurerm_role_assignment.kv_deployer]
  lifecycle {
    ignore_changes = [expiration_date]
  }
}
