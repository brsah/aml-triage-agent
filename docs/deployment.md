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

## Free public demo (Oracle Cloud Always Free, `deploy/oracle-free`)

The cloud modules above are production-shaped and cost money. For a portfolio demo, the whole
stack runs on one Oracle Cloud **Always Free** Arm VM (Ampere A1, 4 OCPU / 24 GB) with
`docker compose`. Caddy (automatic Let's Encrypt HTTPS) is the only public service; the LLM
is Ollama on the CPU (`qwen2.5:3b`, the project default), so there is no API bill.

What visitors get: a sign-in page with a one-click **read-only demo login** (role `auditor`)
showing synthetic alerts, risk scores, a few investigations awaiting approval, evidence with
citations, and the audit trail (without IP addresses or login names). Visitors cannot start investigations or record decisions, so
they cannot load the CPU or change the demo.

Limits: one VM (no high availability, no managed backups), slow CPU-only investigations, and
synthetic data only. Oracle may reclaim Always Free VMs that stay idle for 7 days (CPU,
network, and memory usage all very low); check the current
[Always Free policy](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm).

### Step by step

1. **Oracle Cloud account**: sign up at <https://www.oracle.com/cloud/free/> (a card is
   needed for verification; Always Free resources are not charged). Choose your **home
   region** carefully: Always Free Arm capacity exists only there and cannot be moved later.
2. **Create the VM**: console -> **Compute -> Instances -> Create instance**.
    - Image: **Canonical Ubuntu 24.04** (the non-minimal one).
    - Shape: **Change shape -> Ampere -> VM.Standard.A1.Flex**, 4 OCPUs, 24 GB memory
      (labelled "Always Free-eligible").
    - Networking: keep the default new VCN and public subnet, **assign a public IPv4 address**.
    - SSH keys: **Generate a key pair for me** and download the private key (or upload your
      own public key).
    - Boot volume: 100 GB is plenty (Always Free includes 200 GB in total).
    - "Out of capacity": try another availability domain, fewer OCPUs (2 OCPU / 12 GB also
      works), or retry later.
3. **Open ports 80 and 443 in the VCN**: instance page -> **Virtual cloud network** -> the
   subnet -> **Security list** -> **Add ingress rules**: source `0.0.0.0/0`, TCP, destination
   ports `80,443`. (`setup.sh` opens the VM's own firewall.)
4. **Free hostnames**: sign in at <https://www.duckdns.org>, create two subdomains (for
   example `argus-demo` and `argus-demo-api`) and set both to the VM's **public IP**. Your own
   domain works the same way with two A records.
5. **Connect and run the setup** (from your PC; Windows 10+ has `ssh` built in):

    ```bash
    ssh -i path/to/private.key ubuntu@<public-ip>
    git clone https://github.com/<owner>/aml-triage-agent.git
    cd aml-triage-agent/deploy/oracle-free
    APP_DOMAIN=argus-demo.duckdns.org API_DOMAIN=argus-demo-api.duckdns.org ./setup.sh
    ```

    The script installs Docker, opens the firewall, writes random secrets to `.env` (mode
    600, git-ignored), builds the images for Arm (the BGE model is baked in), starts the
    stack, pulls the Ollama model, runs `argus bootstrap` (documents, index, `admin`) and
    `argus demo-seed` (synthetic data, risk scores, three investigations, the `demo` login).
    The first run takes a while; re-running it is safe.
6. **Open** `https://argus-demo.duckdns.org` and click **Use demo login**. Your own admin
   password is `ARGUS_BOOTSTRAP_ADMIN_PASSWORD` in `.env`.
7. **Show the full workflow** (optional, recommended): as admin, create an analyst and a
   manager under **Settings -> Users**; start an investigation as the analyst and approve it
   as the manager. Decisions are always made by people, so the demo seed never records one.

Updating later: `git pull && docker compose build migrate frontend && docker compose up -d` in
`deploy/oracle-free` (`api`, `worker` and `migrate` share one image, so build it once). To change
the demo password, edit `ARGUS_DEMO_PASSWORD` in `.env` before the first `demo-seed` (it is
baked into the frontend build, and an existing `demo` user is never modified).

### Same setup on a Google Cloud free-trial VM

Google Cloud's Always Free VM (e2-micro, 1 GB) is too small, but the new-account trial credit
runs the same setup for a limited time (the VM stops when the trial ends unless the account is
upgraded). Differences from the Oracle steps: create a Compute Engine VM with **Ubuntu 24.04
LTS (x86/64)**, machine type **e2-standard-4** (4 vCPU, 16 GB), a 50 GB disk, **Allow HTTP
traffic** and **Allow HTTPS traffic** ticked, and a **reserved static external IP** (an
ephemeral IP changes on every stop/start). Connect with the console's **SSH** button, then run
step 5 unchanged. Set a billing budget alert first and check the cost of running the VM
around the clock in the [pricing calculator](https://cloud.google.com/products/calculator).

## Any Kubernetes

```bash
helm upgrade --install argus deploy/helm/argus -n argus --create-namespace \
  --set image.backend=... --set image.frontend=... \
  --set existingSecret=argus-secrets --set rabbitmq.existingSecret=argus-rabbitmq
```
