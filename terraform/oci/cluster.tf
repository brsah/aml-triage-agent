# --- Vault + master encryption key (bucket, secrets, boot volumes) ---

resource "oci_kms_vault" "main" {
  compartment_id = var.compartment_ocid
  display_name   = "vault-${local.prefix}"
  vault_type     = local.prod ? "VIRTUAL_PRIVATE" : "DEFAULT"
  freeform_tags  = local.tags
}

resource "oci_kms_key" "main" {
  compartment_id      = var.compartment_ocid
  display_name        = "key-${local.prefix}"
  management_endpoint = oci_kms_vault.main.management_endpoint
  protection_mode     = "HSM"
  key_shape {
    algorithm = "AES"
    length    = 32
  }
}

# --- OKE (enhanced cluster, VCN-native pod networking, private workers) ---

resource "oci_containerengine_cluster" "main" {
  compartment_id     = var.compartment_ocid
  name               = "oke-${local.prefix}"
  kubernetes_version = var.kubernetes_version
  vcn_id             = oci_core_vcn.main.id
  type               = "ENHANCED_CLUSTER"
  kms_key_id         = oci_kms_key.main.id
  cluster_pod_network_options {
    cni_type = "OCI_VCN_IP_NATIVE"
  }
  endpoint_config {
    subnet_id            = oci_core_subnet.main["api"].id
    is_public_ip_enabled = false
    nsg_ids              = [oci_core_network_security_group.nsg["k8s-api"].id]
  }
  options {
    service_lb_subnet_ids = [oci_core_subnet.main["lb"].id]
    persistent_volume_config {
      freeform_tags = local.tags
    }
  }
  freeform_tags = local.tags
}

data "oci_containerengine_node_pool_option" "images" {
  node_pool_option_id = oci_containerengine_cluster.main.id
  compartment_id      = var.compartment_ocid
}

locals {
  k8s_minor = regex("^v?(\\d+\\.\\d+)", var.kubernetes_version)[0]
  node_image = [
    for s in data.oci_containerengine_node_pool_option.images.sources : s.image_id
    if length(regexall("Oracle-Linux-8.*OKE-${local.k8s_minor}", s.source_name)) > 0
    && length(regexall("aarch64|GPU", s.source_name)) == 0
  ][0]
}

resource "oci_containerengine_node_pool" "workers" {
  compartment_id     = var.compartment_ocid
  cluster_id         = oci_containerengine_cluster.main.id
  name               = "np-${local.prefix}"
  kubernetes_version = var.kubernetes_version
  node_shape         = var.node_shape
  node_shape_config {
    ocpus         = var.node_ocpus
    memory_in_gbs = var.node_memory_gbs
  }
  node_source_details {
    source_type             = "IMAGE"
    image_id                = local.node_image
    boot_volume_size_in_gbs = 100
  }
  node_config_details {
    size                                = var.node_count
    nsg_ids                             = [oci_core_network_security_group.nsg["nodes"].id]
    kms_key_id                          = oci_kms_key.main.id
    is_pv_encryption_in_transit_enabled = true
    dynamic "placement_configs" {
      for_each = local.ads
      content {
        availability_domain = placement_configs.value
        subnet_id           = oci_core_subnet.main["nodes"].id
      }
    }
    node_pool_pod_network_option_details {
      cni_type       = "OCI_VCN_IP_NATIVE"
      pod_subnet_ids = [oci_core_subnet.main["pods"].id]
      pod_nsg_ids    = [oci_core_network_security_group.nsg["nodes"].id]
    }
  }
  node_eviction_node_pool_settings {
    eviction_grace_duration = "PT30M"
  }
  initial_node_labels {
    key   = "argus.io/pool"
    value = "workers"
  }
  freeform_tags = local.tags
}

# --- OCI Database with PostgreSQL 16 (2 nodes: primary + read replica endpoint) ---

resource "random_password" "db" {
  length           = 32
  special          = true
  override_special = "#%+=-_"
  min_special      = 1
  min_upper        = 1
  min_lower        = 1
  min_numeric      = 1
}

resource "oci_psql_db_system" "main" {
  compartment_id              = var.compartment_ocid
  display_name                = "psql-${local.prefix}"
  db_version                  = "16"
  shape                       = var.psql_shape
  instance_ocpu_count         = var.psql_ocpus
  instance_memory_size_in_gbs = var.psql_memory_gbs
  instance_count              = local.prod ? 2 : 1
  network_details {
    subnet_id = oci_core_subnet.main["data"].id
    nsg_ids   = [oci_core_network_security_group.nsg["data"].id]
  }
  storage_details {
    is_regionally_durable = true
    system_type           = "OCI_OPTIMIZED_STORAGE"
  }
  credentials {
    username = "argus"
    password_details {
      password_type = "PLAIN_TEXT" # gitleaks:allow (enum name; value is random_password.db)
      password      = random_password.db.result
    }
  }
  management_policy {
    maintenance_window_start = "SUN 04:00"
    backup_policy {
      kind           = "DAILY"
      backup_start   = "02:00"
      retention_days = 35
    }
  }
  freeform_tags = local.tags
}

# --- OCI Cache (managed Redis-compatible) for shared rate limits ---

resource "oci_redis_redis_cluster" "main" {
  compartment_id     = var.compartment_ocid
  display_name       = "redis-${local.prefix}"
  node_count         = local.prod ? 3 : 1
  node_memory_in_gbs = var.redis_memory_gbs
  software_version   = "REDIS_7_0"
  subnet_id          = oci_core_subnet.main["data"].id
  nsg_ids            = [oci_core_network_security_group.nsg["data"].id]
  freeform_tags      = local.tags
}

# --- Object Storage: documents and model artifacts (KMS, versioned, private) ---

resource "oci_objectstorage_bucket" "artifacts" {
  compartment_id = var.compartment_ocid
  namespace      = data.oci_objectstorage_namespace.ns.namespace
  name           = "${local.prefix}-artifacts"
  access_type    = "NoPublicAccess"
  versioning     = "Enabled"
  kms_key_id     = oci_kms_key.main.id
  freeform_tags  = local.tags
}

# --- application secrets in OCI Vault (source of truth) ---

resource "random_password" "jwt" {
  length  = 64
  special = false
}

resource "random_password" "rabbitmq" {
  length  = 40
  special = false
}

resource "random_password" "erlang_cookie" {
  length  = 64
  special = false
}

locals {
  psql_host = oci_psql_db_system.main.network_details[0].primary_db_endpoint_private_ip
  app_secrets = {
    ARGUS_DATABASE_URL = "postgresql+psycopg://argus:${urlencode(random_password.db.result)}@${local.psql_host}:5432/postgres?sslmode=require"
    ARGUS_JWT_SECRET   = random_password.jwt.result
    ARGUS_REDIS_URL    = "rediss://${oci_redis_redis_cluster.main.primary_fqdn}:6379/0"
    ARGUS_RABBITMQ_URL = "amqp://argus:${random_password.rabbitmq.result}@argus-rabbitmq:5672/"
  }
}

resource "oci_vault_secret" "app" {
  for_each       = local.app_secrets
  compartment_id = var.compartment_ocid
  vault_id       = oci_kms_vault.main.id
  key_id         = oci_kms_key.main.id
  secret_name    = "${local.prefix}-${lower(replace(each.key, "_", "-"))}"
  secret_content {
    content_type = "BASE64"
    content      = base64encode(each.value)
  }
  freeform_tags = local.tags
}
