# Argus AI

Argus AI is an anti-money-laundering (AML) investigation platform. Deterministic rules and an
XGBoost model flag suspicious activity. A LangGraph agent gathers evidence, retrieves cited
regulatory and internal-policy guidance, and drafts an explainable recommendation. A
deterministic verifier blocks hallucinated claims, and **a human makes every decision**.

!!! warning "What this is and is not"
    Argus runs on **synthetic data** and a **fictional sample policy**. It demonstrates how
    to engineer a controlled, auditable AI workflow; it is not legal or compliance advice, and
    none of its detection or model metrics describe real-world performance.

## Non-negotiable invariants

1. **The LLM never creates alerts and never decides.** Rules (and the ML score) raise alerts;
   only `POST /approvals` by a manager/admin, who did not start the investigation, finalizes.
2. **LLM output must pass the verifier.** After 2 failed retries the investigation is marked
   `unverified` and still shown, clearly flagged. Failures are never hidden.
3. **Labels never reach runtime.** Only `eval/` and the offline trainer `ml/train.py` read them.
4. **Tools are read-only** typed functions; database access is parameterized SQLAlchemy only.
5. **Memos and retrieved text are untrusted data**, wrapped in `<untrusted>` tags and scanned
   for prompt-injection patterns that are shown to the reviewer.
6. **No invented metrics.** Numbers in these docs come from real runs or say `TBD`.

## Where to go next

- [Getting started](getting-started.md): run the full stack locally with Docker Compose.
- [Architecture](architecture.md): components, data flow, and why each piece exists.
- [Investigation agent](agent.md): the 12-node graph, verifier, and guardrails.
- [Deployment](deployment.md): AWS, Azure, and OCI with Terraform; Kubernetes with Helm.
