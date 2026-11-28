# One customer-managed key encrypts the database, cache, broker logs, S3, secrets, and logs.
data "aws_caller_identity" "current" {}

resource "aws_kms_key" "main" {
  description             = "${local.prefix} data-at-rest encryption"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "AccountAdmin"
        Effect    = "Allow"
        Principal = { AWS = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:root" }
        Action    = "kms:*"
        Resource  = "*"
      },
      {
        Sid       = "CloudWatchLogs"
        Effect    = "Allow"
        Principal = { Service = "logs.${var.region}.amazonaws.com" }
        Action    = ["kms:Encrypt*", "kms:Decrypt*", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:Describe*"]
        Resource  = "*"
      },
    ]
  })
}

resource "aws_kms_alias" "main" {
  name          = "alias/${local.prefix}"
  target_key_id = aws_kms_key.main.key_id
}

# --- security groups: least privilege, SG-to-SG references only ---

resource "aws_security_group" "alb" {
  name_prefix = "${local.prefix}-alb-"
  vpc_id      = module.vpc.vpc_id
  description = "Public HTTPS load balancer"
  ingress {
    description = "HTTPS"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  ingress {
    description = "HTTP (redirected to HTTPS)"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    description = "To tasks in the VPC"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = [var.vpc_cidr]
  }
}

resource "aws_security_group" "tasks" {
  name_prefix = "${local.prefix}-tasks-"
  vpc_id      = module.vpc.vpc_id
  description = "ECS tasks (API, worker, frontend)"
  ingress {
    description     = "API and frontend from the ALB"
    from_port       = 8000
    to_port         = 8080
    protocol        = "tcp"
    security_groups = [aws_security_group.alb.id]
  }
  egress {
    description = "Database, cache, broker and VPC endpoints"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = [var.vpc_cidr]
  }
  # HTTPS only, via NAT: hosted LLM / embedding APIs (OpenAI, Azure OpenAI) and AWS public
  # endpoints have no fixed IP ranges to allow-list.
  #trivy:ignore:AWS-0104
  #trivy:ignore:AVD-AWS-0104
  egress {
    description = "HTTPS to hosted LLM APIs and AWS services"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "data" {
  name_prefix = "${local.prefix}-data-"
  vpc_id      = module.vpc.vpc_id
  description = "PostgreSQL, Redis, RabbitMQ: reachable only from ECS tasks"
  ingress {
    description     = "PostgreSQL"
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_security_group.tasks.id]
  }
  ingress {
    description     = "Redis (TLS)"
    from_port       = 6379
    to_port         = 6379
    protocol        = "tcp"
    security_groups = [aws_security_group.tasks.id]
  }
  ingress {
    description     = "AMQPS"
    from_port       = 5671
    to_port         = 5671
    protocol        = "tcp"
    security_groups = [aws_security_group.tasks.id]
  }
}

# --- secrets (generated here, never in tfvars or images) ---

resource "random_password" "db" {
  length  = 40
  special = false
}

resource "random_password" "admin" {
  length  = 32
  special = false
}

resource "random_password" "jwt" {
  length  = 64
  special = false
}

resource "random_password" "redis" {
  length  = 48
  special = false
}

resource "random_password" "mq" {
  length  = 40
  special = false
}

resource "aws_secretsmanager_secret" "app" {
  for_each                = toset(["database-url", "jwt-secret", "redis-url", "rabbitmq-url", "admin-password"])
  name                    = "${local.prefix}/${each.value}"
  kms_key_id              = aws_kms_key.main.arn
  recovery_window_in_days = 30
}

locals {
  mq_host = replace(replace(aws_mq_broker.rabbitmq.instances[0].endpoints[0], "amqps://", ""), ":5671", "")
  secret_values = {
    "database-url" = "postgresql+psycopg://argus:${random_password.db.result}@${aws_db_instance.primary.address}:5432/argus?sslmode=require"
    "jwt-secret"   = random_password.jwt.result
    "redis-url"    = "rediss://:${random_password.redis.result}@${aws_elasticache_replication_group.redis.primary_endpoint_address}:6379/0"
    "rabbitmq-url" = "amqps://argus:${random_password.mq.result}@${local.mq_host}:5671/"
    # First admin's password (user "admin"); read it once from Secrets Manager, then rotate it in the UI.
    "admin-password" = random_password.admin.result
  }
}

resource "aws_secretsmanager_secret_version" "app" {
  for_each      = aws_secretsmanager_secret.app
  secret_id     = each.value.id
  secret_string = local.secret_values[each.key]
}
