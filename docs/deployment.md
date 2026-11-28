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

### First deployment

1. **Bootstrap the account once** (administrator credentials, from your machine). This creates
   the Terraform state bucket and lock table, the ECR repositories, the GitHub OIDC provider,
   and the deploy role (session up to 4 hours, trusted only for this repository's `staging`
   and `prod` environments). Its state is local: keep `terraform.tfstate` safe.

    ```bash
    cd terraform/aws-bootstrap
    cp terraform.tfvars.example terraform.tfvars   # set github_repository
    terraform init && terraform apply
    terraform output github_environment_variables
    ```

    The deploy role gets `AdministratorAccess` by default (`deploy_policy_arns`); replace it
    with a scoped policy once the stack is stable.

2. **Certificate**: request one ACM certificate (same region) for the dashboard and API
   hostnames, validated through DNS.
3. **LLM key**: store the OpenAI (or Azure OpenAI) key in Secrets Manager. Fargate has no
   GPUs, so Ollama is not used on AWS.
4. **GitHub environments** `staging` and `prod` (required reviewers on `prod`) with the
   variables from step 1 plus `APP_DOMAIN`, `API_DOMAIN`, `CERTIFICATE_ARN`, and
   `LLM_API_KEY_SECRET_ARN`.
5. **Run `deploy`** (Actions, `cloud = aws`) with **bootstrap** ticked. After the migrations
   it runs the one-off `argus bootstrap` task: it downloads the FinCEN documents (to `/tmp`,
   since the root filesystem is read-only), indexes them with the internal policies into
   pgvector, and creates the user `admin` with a generated password stored in Secrets
   Manager (secret `argus-<env>/admin-password`; the run summary links it). The task is
   idempotent: re-running it re-indexes and never creates a second admin.
6. **DNS**: point both hostnames at the load balancer (`terraform output alb_dns_name`).
7. Sign in as `admin`, create the analysts and managers under **Settings -> Users**, then
   change or retire the bootstrap admin.

Later deployments run `deploy` without **bootstrap**. Release images contain the BGE embedding
model (CI builds them with `PRELOAD_EMBEDDINGS=true`) and every deployed container sets
`HF_HUB_OFFLINE=1`, so nothing is downloaded at runtime.

To work with the stack by hand (plans, outputs), use the backend created in step 1:

```bash
cd terraform/aws
cp backend.hcl.example backend.hcl && cp terraform.tfvars.example terraform.tfvars   # edit both
terraform init -backend-config=backend.hcl
terraform plan -out tfplan
```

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
