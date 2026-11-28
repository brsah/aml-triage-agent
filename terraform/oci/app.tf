# Installs the Argus Helm chart (deploy/helm/argus) onto OKE. The Kubernetes API endpoint is
# private, so run this from a runner inside the VCN (or via the OCI Bastion service).

data "oci_containerengine_cluster_kube_config" "main" {
  cluster_id = oci_containerengine_cluster.main.id
  endpoint   = "PRIVATE_ENDPOINT"
}

locals {
  kubeconfig = yamldecode(data.oci_containerengine_cluster_kube_config.main.content)
}

provider "helm" {
  kubernetes {
    host                   = local.kubeconfig.clusters[0].cluster.server
    cluster_ca_certificate = base64decode(local.kubeconfig.clusters[0].cluster["certificate-authority-data"])
    exec {
      api_version = "client.authentication.k8s.io/v1beta1"
      command     = "oci"
      args        = ["ce", "cluster", "generate-token", "--cluster-id", oci_containerengine_cluster.main.id, "--region", var.region]
    }
  }
}

resource "helm_release" "argus" {
  count            = var.deploy_app ? 1 : 0
  name             = "argus"
  namespace        = "argus"
  create_namespace = true
  chart            = "${path.module}/../../deploy/helm/argus"
  atomic           = true
  cleanup_on_fail  = true
  timeout          = 1800
  wait             = true

  values = [yamlencode({
    image = {
      backend  = var.backend_image
      frontend = var.frontend_image
    }
    config = {
      ARGUS_ENVIRONMENT         = "production"
      ARGUS_DISPATCH_MODE       = "rabbitmq"
      ARGUS_LLM_PROVIDER        = var.llm_provider
      ARGUS_TRUST_FORWARDED_FOR = "true"
      ARGUS_JSON_LOGS           = "true"
      ARGUS_CORS_ORIGINS        = jsonencode(["https://${var.app_host}"])
    }
    frontend = { apiOrigin = "https://${var.api_host}" }
    ingress  = { appHost = var.app_host, apiHost = var.api_host }
  })]

  dynamic "set_sensitive" {
    for_each = merge(
      local.app_secrets,
      var.llm_api_key == "" ? {} : { ARGUS_OPENAI_API_KEY = var.llm_api_key },
    )
    content {
      name  = "secrets.${set_sensitive.key}"
      value = set_sensitive.value
    }
  }

  set_sensitive {
    name  = "rabbitmq.password"
    value = random_password.rabbitmq.result
  }

  set_sensitive {
    name  = "rabbitmq.erlangCookie"
    value = random_password.erlang_cookie.result
  }

  depends_on = [oci_containerengine_node_pool.workers, oci_psql_db_system.main]
}
