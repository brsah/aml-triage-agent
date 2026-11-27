output "cluster_id" {
  value = oci_containerengine_cluster.main.id
}

output "postgres_primary_ip" {
  value = local.psql_host
}

output "redis_fqdn" {
  value = oci_redis_redis_cluster.main.primary_fqdn
}

output "artifacts_bucket" {
  value = oci_objectstorage_bucket.artifacts.name
}

output "vault_id" {
  value = oci_kms_vault.main.id
}
