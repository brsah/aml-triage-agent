output "alb_dns_name" {
  description = "Point app_domain and api_domain (CNAME/alias) here"
  value       = aws_lb.main.dns_name
}

output "ecs_cluster" {
  value = aws_ecs_cluster.main.name
}

output "bootstrap_task_definition" {
  description = "First-run setup task (documents, index, first admin); deploy.yml runs it on request"
  value       = aws_ecs_task_definition.backend["bootstrap"].arn
}

output "admin_password_secret_arn" {
  description = "Secrets Manager secret with the first admin's password (username: admin)"
  value       = aws_secretsmanager_secret.app["admin-password"].arn
}

output "migrate_task_definition" {
  description = "Run once per deploy before updating services (see .github/workflows/deploy.yml)"
  value       = aws_ecs_task_definition.backend["migrate"].arn
}

output "private_subnets" {
  value = module.vpc.private_subnets
}

output "task_security_group" {
  value = aws_security_group.tasks.id
}

output "database_endpoint" {
  value = aws_db_instance.primary.address
}

output "database_replica_endpoint" {
  value = aws_db_instance.replica.address
}

output "artifacts_bucket" {
  value = aws_s3_bucket.artifacts.bucket
}

output "kms_key_arn" {
  value = aws_kms_key.main.arn
}
