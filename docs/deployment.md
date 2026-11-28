# Deployment

All three clouds share the same images (built, scanned, and pushed to GHCR by CI) and the same
order of operations: **mirror images -> run migrations -> roll out**. Deployments are manual
(`deploy.yml`, `workflow_dispatch`) and gated by GitHub Environments (`staging`, `prod`)
with required reviewers.

Every module passes `terraform validate` in CI. Nothing in this repository has been applied
to a real cloud account; plan carefully in a sandbox subscription/account first.

## AWS (`terraform/aws`)

| Component | Service |
|---|---|
| Compute | ECS Fargate: `api`, `worker`, `frontend` (read-only root FS, non-root, circuit-breaker rollback) |
| Edge | ALB (HTTPS, TLS 1.3 policy, HTTP->HTTPS, `/metrics` blocked) + WAF managed rules + rate limit |
| Database | RDS PostgreSQL 16, Multi-AZ, KMS, 35-day backups, Performance Insights, read replica |
| Queue | Amazon MQ for RabbitMQ (multi-AZ cluster, AMQPS) |
| Cache | ElastiCache Redis 7 (TLS, AUTH, KMS) |
| Storage | S3 (KMS, versioning, public access blocked, TLS-only policy) |
| Secrets | Secrets Manager (generated passwords and URLs, KMS) |
| Network | 3-AZ VPC, NAT per AZ in prod, VPC endpoints, flow logs |
| Scaling | API on CPU; workers on RabbitMQ ready messages per running worker |

```bash
cd terraform/aws
cp backend.hcl.example backend.hcl && cp terraform.tfvars.example terraform.tfvars   # edit both
terraform init -backend-config=backend.hcl
terraform plan -out tfplan && terraform apply tfplan
```

The hosted LLM key is created out of band in Secrets Manager and passed as
`llm_api_key_secret_arn` (Fargate has no GPUs, so Ollama is not used on AWS).

## Azure (`terraform/azure`)

| Component | Service |
|---|---|
| Compute | Container Apps: `api` (HTTP scaling), `worker` (KEDA RabbitMQ scaler), `web`; migration Container Apps Job |
| Database | PostgreSQL Flexible Server 16, private VNet integration, pgvector allow-listed, TLS, zone-redundant HA, geo backups, replica |
| Secrets | Key Vault (RBAC, purge protection, private endpoint), read by a user-assigned identity |
| Storage | StorageV2, GZRS in prod, customer-managed Key Vault key (auto-rotated) + infrastructure encryption, audit logs to Log Analytics |
| Cache | Azure Cache for Redis (TLS 1.2, private endpoint) |
| Registry | ACR Premium, pulled with managed identity (admin user disabled) |
| Queue | **Managed RabbitMQ via `external_rabbitmq_url`** (e.g. CloudAMQP). Azure has no first-party RabbitMQ; without the URL a single-replica RabbitMQ Container App is deployed, which is suitable for dev/staging only |

## Oracle Cloud (`terraform/oci` + `deploy/helm/argus`)

| Component | Service |
|---|---|
| Compute | OKE enhanced cluster, private API endpoint, VCN-native pod networking, encrypted volumes |
| App | Helm chart: API/worker/frontend with HPA, PDB, topology spread, restricted security contexts, default-deny NetworkPolicies, pre-upgrade migration Job, ingress |
| Queue | 3-node RabbitMQ StatefulSet in the chart (Kubernetes peer discovery, quorum queues) |
| Database | OCI Database with PostgreSQL 16 (2 nodes: primary + reader) |
| Cache | OCI Cache (Redis-compatible) |
| Storage and secrets | Object Storage (KMS, versioned); OCI Vault with an HSM-protected key |

The OKE API endpoint is private, so `terraform apply` (which installs the Helm release) runs
from a self-hosted runner inside the VCN or through OCI Bastion. The ingress controller and
TLS certificate (`argus-tls`) are cluster prerequisites.

## Any Kubernetes

```bash
helm upgrade --install argus deploy/helm/argus -n argus --create-namespace \
  --set image.backend=... --set image.frontend=... \
  --set existingSecret=argus-secrets --set rabbitmq.existingSecret=argus-rabbitmq
```
