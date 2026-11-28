output "github_environment_variables" {
  description = "Set these as variables on the GitHub staging and prod environments"
  value = {
    AWS_DEPLOY_ROLE_ARN = aws_iam_role.deploy.arn
    AWS_REGION          = var.region
    TF_STATE_BUCKET     = aws_s3_bucket.state.bucket
    TF_LOCK_TABLE       = aws_dynamodb_table.locks.name
  }
}

output "ecr_repositories" {
  description = "ECR repositories that deploy.yml mirrors the GHCR images into"
  value       = { for k, r in aws_ecr_repository.app : k => r.repository_url }
}

output "kms_key_arn" {
  description = "Key encrypting the state bucket, lock table and images"
  value       = aws_kms_key.bootstrap.arn
}
