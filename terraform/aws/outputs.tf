output "alb_dns_name" {
  description = "Point app_domain and api_domain (CNAME/alias) here"
  value       = aws_lb.main.dns_name
}

output "ecs_cluster" {
  value = aws_ecs_cluster.main.name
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
