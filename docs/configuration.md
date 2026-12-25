# Configuration

Every setting in `src/argus/config.py` can be set with an `ARGUS_`-prefixed environment
variable (lists and objects as JSON). Deployed environments inject secrets from the cloud
secrets manager.

| Group | Key settings (default) |
|---|---|
| Runtime | `ENVIRONMENT` (development; `production` enforces secrets), `LOG_LEVEL` (INFO), `JSON_LOGS` (true), `OTEL_ENDPOINT` |
| Database | `DATABASE_URL` (local compose URL), `DB_POOL_SIZE` (5) |
| Auth | `JWT_SECRET` (dev placeholder; must be ≥ 32 unique chars in production), `JWT_ALGORITHM` (HS256), `JWT_ISSUER`, `JWT_AUDIENCE`, `ACCESS_TOKEN_MINUTES` (30) |
| Hardening | `CORS_ORIGINS`, `RATE_LIMIT_PER_MINUTE` (120), `LOGIN_RATE_LIMIT_PER_MINUTE` (5), `REDIS_URL`, `TRUST_FORWARDED_FOR` (false), `DEMO_USERNAME` (empty; the public demo account, whose audit trail hides IP addresses and login names), `MAX_REQUEST_BYTES`, `MAX_INGEST_BATCH` (1000), `METRICS_TOKEN` |
| Queue | `DISPATCH_MODE` (inline / rabbitmq), `RABBITMQ_URL`, `INVESTIGATION_QUEUE`, `WORKER_PREFETCH` (1) |
| LLM | `LLM_PROVIDER` (ollama / openai / azure_openai), `LLM_MODEL` (qwen2.5:3b), `OPENAI_API_KEY`, `OPENAI_MODEL`, `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEPLOYMENT`, `AZURE_OPENAI_API_KEY`, `LLM_TIMEOUT_S` (60), `MAX_RETRIES` (2) |
| RAG | `EMBED_PROVIDER` (sentence_transformers / openai / azure_openai), `EMBED_MODEL` (BAAI/bge-large-en-v1.5), `EMBED_DIM` (1024), `CHUNK_CHARS` (1200), `CHUNK_OVERLAP_CHARS` (200), `RETRIEVE_K` (4), `POLICY_K` (2), `NO_ANSWER_THRESHOLD` (0.6, provisional) |
| Rules | structuring, pass-through, fan-in, high-risk geography (`HIGH_RISK_COUNTRIES`), velocity, dormancy, and severity thresholds; also adjustable at runtime by admins via `PUT /config` (audited, allow-listed) |
| ML | `MODEL_DIR` (models) |
