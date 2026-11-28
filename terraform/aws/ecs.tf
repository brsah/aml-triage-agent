resource "aws_ecs_cluster" "main" {
  name = local.prefix
  setting {
    name  = "containerInsights"
    value = "enhanced"
  }
}

resource "aws_cloudwatch_log_group" "app" {
  for_each          = toset(["api", "worker", "frontend", "migrate", "bootstrap"])
  name              = "/argus/${var.environment}/${each.value}"
  retention_in_days = var.log_retention_days
  kms_key_id        = aws_kms_key.main.arn
}

# --- IAM: execution role pulls images and injects secrets; task role is minimal ---

data "aws_iam_policy_document" "ecs_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  name_prefix        = "${local.prefix}-exec-"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

locals {
  secret_arns = concat(
    [for s in aws_secretsmanager_secret.app : s.arn],
    var.llm_api_key_secret_arn == "" ? [] : [var.llm_api_key_secret_arn],
  )
}

resource "aws_iam_role_policy" "execution_secrets" {
  role = aws_iam_role.execution.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["secretsmanager:GetSecretValue"], Resource = local.secret_arns },
      { Effect = "Allow", Action = ["kms:Decrypt"], Resource = [aws_kms_key.main.arn] },
    ]
  })
}

resource "aws_iam_role" "task" {
  name_prefix        = "${local.prefix}-task-"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy" "task" {
  role = aws_iam_role.task.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:ListBucket"]
        Resource = [aws_s3_bucket.artifacts.arn, "${aws_s3_bucket.artifacts.arn}/*"]
      },
      { Effect = "Allow", Action = ["kms:Decrypt"], Resource = [aws_kms_key.main.arn] },
    ]
  })
}

# --- task definitions ---

locals {
  backend_env = [
    { name = "ARGUS_ENVIRONMENT", value = "production" },
    { name = "ARGUS_DISPATCH_MODE", value = "rabbitmq" },
    { name = "ARGUS_LLM_PROVIDER", value = var.llm_provider },
    { name = "ARGUS_TRUST_FORWARDED_FOR", value = "true" },
    { name = "ARGUS_CORS_ORIGINS", value = jsonencode(["https://${var.app_domain}"]) },
    { name = "ARGUS_OTEL_ENDPOINT", value = var.otel_endpoint },
    { name = "ARGUS_JSON_LOGS", value = "true" },
    # The BGE model is baked into the image (PRELOAD_EMBEDDINGS=true); never download at runtime.
    { name = "HF_HUB_OFFLINE", value = "1" },
  ]
  backend_secrets = concat(
    [
      { name = "ARGUS_DATABASE_URL", valueFrom = aws_secretsmanager_secret.app["database-url"].arn },
      { name = "ARGUS_JWT_SECRET", valueFrom = aws_secretsmanager_secret.app["jwt-secret"].arn },
      { name = "ARGUS_REDIS_URL", valueFrom = aws_secretsmanager_secret.app["redis-url"].arn },
      { name = "ARGUS_RABBITMQ_URL", valueFrom = aws_secretsmanager_secret.app["rabbitmq-url"].arn },
    ],
    var.llm_api_key_secret_arn == "" ? [] : [
      {
        name      = var.llm_provider == "azure_openai" ? "ARGUS_AZURE_OPENAI_API_KEY" : "ARGUS_OPENAI_API_KEY"
        valueFrom = var.llm_api_key_secret_arn
      }
    ],
  )
  hardening = {
    readonlyRootFilesystem = true
    user                   = "10001:10001"
    linuxParameters        = { initProcessEnabled = true, capabilities = { drop = ["ALL"] } }
    mountPoints            = [{ sourceVolume = "tmp", containerPath = "/tmp", readOnly = false }]
  }
}

locals {
  # Only the bootstrap task receives the generated admin password; regulations are downloaded
  # to /tmp because the root filesystem is read-only (policies stay in the image).
  bootstrap_env = concat(local.backend_env, [
    { name = "ARGUS_REGULATIONS_PATH", value = "/tmp/regulations" },
  ])
  bootstrap_secrets = concat(local.backend_secrets, [
    { name = "ARGUS_BOOTSTRAP_ADMIN_PASSWORD", valueFrom = aws_secretsmanager_secret.app["admin-password"].arn },
  ])
}

resource "aws_ecs_task_definition" "backend" {
  for_each = {
    api     = { cpu = 1024, memory = 4096, command = null, port = 8000 }
    worker  = { cpu = 2048, memory = 8192, command = ["argus", "worker"], port = 9100 }
    migrate = { cpu = 512, memory = 1024, command = ["argus", "db-upgrade"], port = null }
    # First-run setup (idempotent): fetch + index documents, create the first admin.
    bootstrap = { cpu = 2048, memory = 8192, command = ["argus", "bootstrap"], port = null }
  }
  family                   = "${local.prefix}-${each.key}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = each.value.cpu
  memory                   = each.value.memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }
  volume {
    name = "tmp"
  }
  container_definitions = jsonencode([merge(local.hardening, {
    name         = each.key
    image        = var.backend_image
    essential    = true
    command      = each.value.command
    environment  = each.key == "bootstrap" ? local.bootstrap_env : local.backend_env
    secrets      = each.key == "bootstrap" ? local.bootstrap_secrets : local.backend_secrets
    portMappings = each.value.port == null ? [] : [{ containerPort = each.value.port, protocol = "tcp" }]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.app[each.key].name
        awslogs-region        = var.region
        awslogs-stream-prefix = each.key
      }
    }
  })])
}

resource "aws_ecs_task_definition" "frontend" {
  family                   = "${local.prefix}-frontend"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.execution.arn
  dynamic "volume" {
    for_each = toset(["tmp", "nginx-conf", "nginx-cache"])
    content {
      name = volume.value
    }
  }
  container_definitions = jsonencode([{
    readonlyRootFilesystem = true
    user                   = "101:101" # nginx-unprivileged
    linuxParameters        = { initProcessEnabled = true, capabilities = { drop = ["ALL"] } }
    mountPoints = [
      { sourceVolume = "tmp", containerPath = "/tmp", readOnly = false },
      { sourceVolume = "nginx-conf", containerPath = "/etc/nginx/conf.d", readOnly = false },
      { sourceVolume = "nginx-cache", containerPath = "/var/cache/nginx", readOnly = false },
    ]
    name         = "frontend"
    image        = var.frontend_image
    essential    = true
    environment  = [{ name = "API_ORIGIN", value = "https://${var.api_domain}" }]
    portMappings = [{ containerPort = 8080, protocol = "tcp" }]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.app["frontend"].name
        awslogs-region        = var.region
        awslogs-stream-prefix = "frontend"
      }
    }
  }])
}

# --- services ---

locals {
  services = {
    api      = { task = aws_ecs_task_definition.backend["api"].arn, count = var.api_min_tasks, tg = aws_lb_target_group.api.arn, port = 8000 }
    worker   = { task = aws_ecs_task_definition.backend["worker"].arn, count = var.worker_min_tasks, tg = null, port = null }
    frontend = { task = aws_ecs_task_definition.frontend.arn, count = 2, tg = aws_lb_target_group.frontend.arn, port = 8080 }
  }
}

resource "aws_ecs_service" "app" {
  for_each               = local.services
  name                   = each.key
  cluster                = aws_ecs_cluster.main.id
  task_definition        = each.value.task
  desired_count          = each.value.count
  launch_type            = "FARGATE"
  platform_version       = "LATEST"
  propagate_tags         = "SERVICE"
  enable_execute_command = false
  network_configuration {
    subnets          = module.vpc.private_subnets
    security_groups  = [aws_security_group.tasks.id]
    assign_public_ip = false
  }
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
  deployment_minimum_healthy_percent = 100
  deployment_maximum_percent         = 200
  dynamic "load_balancer" {
    for_each = each.value.tg == null ? [] : [each.value]
    content {
      target_group_arn = load_balancer.value.tg
      container_name   = each.key
      container_port   = load_balancer.value.port
    }
  }
  lifecycle {
    ignore_changes = [desired_count] # owned by autoscaling
  }
}

# --- autoscaling: API on CPU and request count, workers on queue depth ---

resource "aws_appautoscaling_target" "app" {
  for_each           = { api = [var.api_min_tasks, var.api_max_tasks], worker = [var.worker_min_tasks, var.worker_max_tasks] }
  service_namespace  = "ecs"
  resource_id        = "service/${aws_ecs_cluster.main.name}/${aws_ecs_service.app[each.key].name}"
  scalable_dimension = "ecs:service:DesiredCount"
  min_capacity       = each.value[0]
  max_capacity       = each.value[1]
}

resource "aws_appautoscaling_policy" "api_cpu" {
  name               = "${local.prefix}-api-cpu"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = "ecs"
  resource_id        = aws_appautoscaling_target.app["api"].resource_id
  scalable_dimension = aws_appautoscaling_target.app["api"].scalable_dimension
  target_tracking_scaling_policy_configuration {
    target_value = 60
    predefined_metric_specification {
      predefined_metric_type = "ECSServiceAverageCPUUtilization"
    }
  }
}

resource "aws_appautoscaling_policy" "worker_queue" {
  name               = "${local.prefix}-worker-queue"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = "ecs"
  resource_id        = aws_appautoscaling_target.app["worker"].resource_id
  scalable_dimension = aws_appautoscaling_target.app["worker"].scalable_dimension
  target_tracking_scaling_policy_configuration {
    target_value       = 5 # ready messages per running worker
    scale_in_cooldown  = 300
    scale_out_cooldown = 60
    customized_metric_specification {
      metrics {
        id          = "backlog"
        expression  = "ready / IF(workers < 1, 1, workers)"
        return_data = true
      }
      metrics {
        id          = "ready"
        return_data = false
        metric_stat {
          stat = "Average"
          metric {
            namespace   = "AWS/AmazonMQ"
            metric_name = "MessageReadyCount"
            dimensions {
              name  = "Broker"
              value = aws_mq_broker.rabbitmq.broker_name
            }
          }
        }
      }
      metrics {
        id          = "workers"
        return_data = false
        metric_stat {
          stat = "Average"
          metric {
            namespace   = "ECS/ContainerInsights"
            metric_name = "RunningTaskCount"
            dimensions {
              name  = "ClusterName"
              value = aws_ecs_cluster.main.name
            }
            dimensions {
              name  = "ServiceName"
              value = aws_ecs_service.app["worker"].name
            }
          }
        }
      }
    }
  }
}
