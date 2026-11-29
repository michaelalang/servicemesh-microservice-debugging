# Distributed Tracing Workshop

OpenShift demo for debugging multi-service latency and failures with **Istio**, **OpenTelemetry**, **Grafana Tempo**, and a single Python app deployed as many named microservices.

Commands and helpers use the current `oc` context and namespace
`distributed-tracing`. Select your target cluster before running them; use
`oc config current-context` to check the selected context. See the
[Istio JWKS CA instructions](cluster/README.md) and
[Dex OIDC setup](k8s/dex/README.md).

Workflow faults/delays use application-level OpenTelemetry baggage. The imported
VirtualServices also retain `x-api-fail` fault injection and 50/50 API
gateway v1/v2 routing.

---

## 1. Prerequisites

- OpenShift (or Kubernetes with Routes / equivalent ingress)
- Istio (revision `default`) with native sidecars
- OpenTelemetry Operator
- cert-manager
- Pull access to `quay.io/rhn_support_milang/distributed-tracing:v1.0.0`

---

## 2. What gets deployed

Everything lands in namespace **`distributed-tracing`**.

| Kind | Name(s) | Role |
|------|---------|------|
| App deployments | `frontend` → … → `backend` (20 services) | Same image; identity via `SERVICE_NAME` / `NEXT_APP` |
| Trace export | `otel-collector:4318` | Existing collector endpoint; standalone Tempo/Grafana Deployments are not applied |
| Ingress | `gateway-v1` + OpenShift Route | TLS entry to `frontend` |
| Mesh policy | Backend RequestAuthentication/AuthorizationPolicy; API gateway DestinationRule | Optional Dex group authorization; v1/v2 subsets |
| OIDC | `dex` + dedicated CA and PVC | Two local users, signed ID tokens over HTTPS |
| OTC CRs | one sidecar collector per app (+ `gateway-v1`) | Receive OTLP, export to the existing collector |

### Application chain (default `NEXT_APP` hops)

```
frontend → api-gateway → auth-service → user-service → session-service
  → catalog-service → search-service → recommendation-service → cart-service
  → order-service → inventory-service → payment-service → billing-service
  → shipping-service → notification-service → review-service → analytics-service
  → reporting-service → audit-service → backend
```

| Deployment | Extra role beyond chain hop |
|------------|-----------------------------|
| `frontend` | Workshop UI; orchestrates chain, CQRS, inbox/outbox |
| `order-service` | CQRS write / command side |
| `catalog-service` | CQRS projection + query side |
| `audit-service` | Inbox consumer for outbox demo |
| `backend` | Chain terminus (no `NEXT_APP`) |

Each app pod typically runs **three containers**: app, Istio sidecar, OpenTelemetry
Collector sidecar. The manifests deploy both `api-gateway-v1` and `api-gateway-v2` for the
`api-gateway` role.

---

## 3. Component map

```mermaid
flowchart TB
  subgraph ingress["Ingress"]
    User["Browser / Workshop UI"]
    Route["OpenShift Route TLS"]
    GW["Istio gateway-v1 :8443"]
    VS["VirtualService frontend-service"]
  end

  subgraph apps["Namespace distributed-tracing"]
    FE["frontend :8080"]
    AG["api-gateway"]
    AUTH["auth-service"]
    MID["other hops"]
    ORD["order-service"]
    CAT["catalog-service"]
    AUD["audit-service"]
    BE["backend"]
  end

  subgraph otel["Tracing pipeline"]
    OTC["OTC sidecar per pod :4317"]
    TraceCollector["Existing otel-collector :4318"]
    Tempo[("External trace backend")]
    Graf["External Grafana"]
  end

  User --> Route --> GW --> VS --> FE
  FE -->|chain NEXT_APP| AG --> AUTH --> MID --> BE
  FE -->|CQRS| ORD --> CAT
  FE -->|outbox| AUD
  FE --> OTC
  AG --> OTC
  AUTH --> OTC
  ORD --> OTC
  CAT --> OTC
  AUD --> OTC
  BE --> OTC
  OTC -->|OTLP| TraceCollector --> Tempo --> Graf
```

### Fault / delay propagation

```mermaid
sequenceDiagram
  participant UI as Workshop UI
  participant FE as frontend
  participant Hop as target service
  participant OTC as OTC sidecar
  participant T as Tempo

  UI->>FE: POST /api/chain with fault and delay fields
  FE->>FE: Set baggage fault.service delay.service delay.seconds
  FE->>Hop: GET /api/chain with W3C baggage
  alt delay matches this hop
    Hop->>Hop: span artificial_delay then sleep
  end
  alt fault matches this hop
    Hop->>Hop: ERROR span and HTTP 500
  end
  Hop->>OTC: OTLP export
  OTC->>T: otlphttp
  Note over T: Default deployment uses notail collectors<br/>Successful and error traces are exported
```

---

## 4. How the pieces interact

### Request path

1. Browser hits the OpenShift Route → Istio `gateway-v1` (HTTPS 8443).
2. VirtualService routes to `frontend:8080`.
3. UI or API starts a workflow; each hop propagates **W3C `traceparent`** and **baggage**.
4. Apps export spans to `http://127.0.0.1:4317` (their local OTC sidecar).
5. OTC ships to the existing `http://otel-collector:4318` receiver; inspect traces in its configured Tempo/Grafana backend.

### Workflows

| Workflow | Entry | Path | Delay window |
|----------|-------|------|--------------|
| Fault / delay chain | `POST /api/chain` | Full 20-hop sync chain | ~1–60s |
| CQRS | `POST /api/cqrs/start` | frontend → order-service (command) → catalog-service (project + query) | 120–300s |
| Inbox / Outbox | `POST /api/outbox/start` | frontend outbox → audit-service inbox (then duplicate delivery) | 120–300s |

Injection is controlled per request:

| JSON field | Values | Effect |
|------------|--------|--------|
| `fault_service` | `"none"`, `"random"`, or service name | Matching hop records exception, span ERROR, HTTP 500 |
| `delay_service` | `"none"`, `"random"`, or service name | Matching hop creates `artificial_delay` and sleeps |
| `delay_seconds` | number (clamped to workflow window) | Sleep duration; omit for random |

Baggage keys: `fault.service`, `delay.service`, `delay.seconds`, plus consumed flags so effects apply once per service.

### Tail sampling (important for delays)

The deployments select the **`*-notail` collectors**, exporting successful and
error traces. The error-only collector CRs remain available but are not selected.
`overlays/notail` remains a compatible entry point for the same injection settings:

```bash
oc -n distributed-tracing apply -k overlays/notail
```

This preserves the `*-notail` injection annotations (full export).

---

## 5. Deploy step by step

### Step 1 — Set the gateway hostname

Edit `k8s/gateway/kustomization.yaml` and set your cluster host:

```yaml
configMapGenerator:
- name: gateway-params
  literals:
  - hostname=tracing.apps.<your-cluster-domain>
```

This value is replaced into the Certificate, Route, Gateway, and VirtualService.

### Step 2 — Configure Dex, then apply the stack

Complete [Dex credentials and CA trust setup](k8s/dex/README.md) first. Update
`jwksResolverExtraRootCA` on your Istio CR using the
[CA trust instructions](cluster/README.md).

```bash
# Workshop stack, including Dex and the backend JWT policies
oc -n distributed-tracing apply -k k8s

# Compatible entry point with the same full-export collector selection
oc -n distributed-tracing apply -k overlays/notail
```

### Step 3 — Wait for readiness

```bash
oc -n distributed-tracing get pods -w
oc -n distributed-tracing get route,gateway,virtualservice
```

Expect app pods with Istio + OTC sidecars, both API gateway versions, `gateway-v1`,
and Dex. The legacy `tempo` and `grafana` Deployment examples remain outside the
default apply path; trace export uses the existing collector endpoint.

### Step 4 — Open the UI

```bash
# Hostname from Step 1
open "https://tracing.apps.<your-cluster-domain>/"
# or /ui
```

### Step 5 — (Optional) Build / push a custom image

```bash
podman build -t quay.io/rhn_support_milang/distributed-tracing:v1.0.0 .
# Multi-arch Tekton pipeline: see pipeline.yml
```

Root kustomize rewrites `localhost/distributed-tracing` → `quay.io/rhn_support_milang/distributed-tracing:v1.0.0`.

### Enable OIDC authorization (optional)

The default `require-backend-jwt` AuthorizationPolicy selects `app: backend`
and `version: v1`. The deployed backend is `v2`, so the default workflow works
without a token. `backend-jwt-auth` still validates tokens when supplied;
omit the Authorization header for the default workflow.

For the OIDC exercise, complete the [Dex setup guide](k8s/dex/README.md), then edit
`k8s/oidc/authorization-policy.yml` to select the deployed backend:

```yaml
spec:
  selector:
    matchLabels:
      app: backend
      version: v2
```

Keep the remaining policy fields. The current group condition,
`subscription-premium`, allows Bob and denies Alice. To allow both users, change
the existing `request.auth.claims[groups]` values to `[tracing-users]`.

```bash
oc -n distributed-tracing apply -k k8s/oidc
```

Backend calls now require an allowed user's token. Add
`-H "Authorization: Bearer ${TOKEN_BOB}"` to the curl examples below for the
premium-only rule. See the [OIDC policy and verification instructions](k8s/dex/README.md#4-enable-the-authorizationpolicy-for-the-oidc-use-case)
for expected responses and checks. `overlays/oidc` uses the same policy file;
applying that overlay alone does not change the selector.

After the exercise, restore `version: v1` in the policy and reapply the command
above to return the current `v2` backend to the default workflow.

---

## 6. Run the demos step by step

### Chain (fault + delay)

1. Open the UI → **Fault / Delay chain**.
2. Pick a fault service (or leave random / No error).
3. Pick a delay service and optional seconds (1.01–60).
4. Submit and inspect the JSON (`fault_triggered`, `delay_triggered`, nested `downstream`).

CLI for the default workflow (no token required):

```bash
export HOST=tracing.apps.<your-cluster-domain>

# Healthy chain
curl -k -X POST "https://${HOST}/api/chain" \
  -H 'Content-Type: application/json' \
  -d '{"fault_service":"none","delay_service":"none"}'

# Pin fault + delay
curl -k -X POST "https://${HOST}/api/chain" \
  -H 'Content-Type: application/json' \
  -d '{"fault_service":"payment-service","delay_service":"inventory-service","delay_seconds":5}'
```

### CQRS

1. UI → **CQRS** (participants: frontend, order-service, catalog-service).
2. Expect 2–5 minutes if a delay is selected.
3. Response includes command write model, projection, and query view.

```bash
curl -k -X POST "https://${HOST}/api/cqrs/start" \
  -H 'Content-Type: application/json' \
  -d '{"item":"widget","quantity":2,"fault_service":"none","delay_service":"order-service","delay_seconds":180}'
```

### Inbox / Outbox

1. UI → **Inbox / Outbox** (frontend → audit-service).
2. First delivery may delay/fault; duplicate delivery is idempotent (no second long sleep).

```bash
curl -k -X POST "https://${HOST}/api/outbox/start" \
  -H 'Content-Type: application/json' \
  -d '{"note":"ship-confirmation","fault_service":"audit-service","delay_service":"none"}'
```

### Discover runtime config

```bash
curl -k "https://${HOST}/api/meta" | jq .
# Or from inside the cluster:
oc -n distributed-tracing exec deploy/frontend -c frontend -- \
  python3 -c 'import urllib.request; print(urllib.request.urlopen("http://localhost:8080/api/meta").read().decode())' | jq .
```

---

## 7. Debug failure and delay injections

Work through these in order.

### Step 1 — Confirm the request chose the right targets

From the UI/API response, note:

- `fault_service` / `fault_triggered`
- `delay_service` / `delay_seconds` / `delay_triggered`
- nested `downstream` (chain) or `command` / `delivery` (CQRS / outbox)

If both are `"none"` or `*_triggered: false`, nothing was injected on that hop.

### Step 2 — Check the target pod logs

```bash
# Example: fault on payment-service
oc -n distributed-tracing logs -l app=payment-service -c payment-service --tail=100

# Example: delay on inventory-service (request blocks for delay_seconds)
oc -n distributed-tracing logs -l app=inventory-service -c inventory-service --tail=100
```

Look for `Random fault triggered in <service>` and long-running requests matching the delay.

### Step 3 — Verify sidecars and inject annotations

```bash
oc -n distributed-tracing get pods
oc -n distributed-tracing get deploy frontend -o yaml | grep -E 'opentelemetry|istio'

# OTC / Istio logs if export looks broken
oc -n distributed-tracing logs -l app=frontend --all-containers --tail=50
```

Pods should show Istio + OTC. Inject annotation is `sidecar.opentelemetry.io/inject: <name>` or `<name>-notail`.

### Step 4 — Find the trace in Grafana / Tempo

Use the Grafana/Tempo connected to the `otel-collector:4318` receiver. The
following port-forward examples only apply if the legacy standalone
Grafana/Tempo Deployments have been installed separately:

```bash
oc -n distributed-tracing port-forward svc/grafana 3000:3000
# http://localhost:3000  →  admin / admin  →  Explore  →  Tempo
```

What to search for:

| Signal | Where |
|--------|--------|
| Span status **Error** | Fault hop |
| Span name `artificial_delay` | Delay hop |
| Attributes `fault.triggered`, `delay.triggered`, `fault.service`, `delay.seconds`, `workflow.name` | Filter / confirm |
| Span `process_business_logic` | Business effects |

Tips:

- If you select the optional error-only collectors, combine a **fault** with a delay to retain the trace.
- The default deployment selects notail collectors, including **delay-only** traces.
- Check retention in the configured trace backend; the inactive standalone Tempo example uses ~3h.

Direct Tempo API (optional):

```bash
oc -n distributed-tracing port-forward svc/tempo 3200:3200
# http://localhost:3200
```

### Step 5 — Mesh / ingress sanity checks

```bash
oc -n distributed-tracing get gateway,virtualservice,destinationrule,serviceentry
oc -n distributed-tracing describe route frontend-route-v1
oc -n distributed-tracing logs -l istio=gateway-v1 --tail=100
```

If the UI never loads, fix hostname / cert / Route before chasing injection.

### Step 6 — Common failure modes

| Symptom | Likely cause |
|---------|----------------|
| No traces for delay-only | Verify the pod still selects its `*-notail` collector and check its exporter |
| HTTP 500 but workflow JSON continues | Expected for demo faults (`fault_triggered`); check Tempo ERROR span |
| Request times out at ~6 minutes | Pattern delay up to 300s; client/gunicorn timeout is 360s — keep delays ≤300 |
| Delay applied twice on same service | Should not happen; consumed baggage / `_mark_downstream_effects_consumed` prevents re-apply |
| Empty Tempo | OTC not injected, wrong Tempo address, or sampling dropped the trace |

---

## 8. Repository layout

| Path | Purpose |
|------|---------|
| `app.py` | Workflows, OTel, fault/delay logic |
| `static/index.html` | Workshop UI |
| `Dockerfile` / `gunicorn_worker.py` | Runtime image (timeout 360s) |
| `k8s/` | Namespace, mesh policy, deployments, services, OTC, gateway |
| `k8s/deploy/` | Running app deployments; inactive Tempo/Grafana examples |
| `k8s/otc/` | Tail-sampling OTC CRs |
| `k8s/otc/no-tail-sampling/` | Full-export OTC CRs |
| `k8s/dex/` | Dex deployment, TLS CA, two-user configuration, token helpers using the current context |
| `k8s/oidc/` | Backend JWT policies; select backend v2 to enable Dex group authorization |
| `overlays/oidc/` | Compatibility alias for the base stack |
| `cluster/` | Instructions for updating the Istio CR's JWKS CA trust field |
| `overlays/notail/` | Switch pods to notail collectors |
| `pipeline.yml` | Tekton multi-arch image build |

---

## 9. Quick reference

| Item | Value |
|------|--------|
| Namespace | `distributed-tracing` |
| App port | `8080` |
| Trace receiver | `http://otel-collector:4318` |
| Standalone Grafana/Tempo examples | Present on disk; excluded from default deployment |
| Chain delay | ~1.01–60s (`CHAIN_DELAY_*` env) |
| CQRS / Outbox delay | 120–300s |
| HTTP timeout | 360s (`HTTP_TIMEOUT_SECONDS`) |
| Default apply | `oc -n distributed-tracing apply -k k8s` |
| Keep all traces | `oc -n distributed-tracing apply -k overlays/notail` |
