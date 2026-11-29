# Dex OIDC for the backend

This deployment issues signed, one-hour ID tokens for two local users in
`distributed-tracing`. Commands and helpers use the current `oc` context.
The manifests are included in `k8s/kustomization.yaml`.
`RequestAuthentication` targets `app: backend` and trusts only Dex. The
`AuthorizationPolicy` intentionally selects `app: backend, version: v1`, while
the deployed backend is `v2`. The default workflow therefore works without a
token. Enable authorization for the OIDC exercise in section 4 below.

`RequestAuthentication` still validates any supplied token: an invalid or expired
token can return 401 even in the default workflow. Omit the Authorization header
when running without authentication. See [Istio RequestAuthentication](https://istio.io/latest/docs/reference/config/security/request_authentication/).

Authorization uses readable `groups` values. Each user has a shared group and a
different subscription group, while both tokens have audience `distributed-tracing`:

| Login | Shared group | Subscription group |
|---|---|---|
| `alice@example.com` | `tracing-users` | `subscription-basic` |
| `bob@example.com` | `tracing-users` | `subscription-premium` |

Dex still encodes the user ID and the `local` connector ID into `sub`, but the
policy does not enumerate subjects. `RequestAuthentication` validates the issuer,
audience and signature. When its selector matches the backend, the Dex
`AuthorizationPolicy` requires a principal from that issuer and the configured
group. The current group is `subscription-premium` (Bob). These subscription
labels are group memberships, not a separate
`subscription` claim. See [Dex's local-user groups configuration](https://github.com/dexidp/dex/blob/v2.46.1/config.yaml.dist),
[Dex scopes and audiences](https://dexidp.io/docs/configuration/custom-scopes-claims-clients/),
and [Istio claim conditions](https://istio.io/latest/docs/reference/config/security/conditions/).

In `k8s/oidc/authorization-policy.yml`, the Dex rule's
`request.auth.claims[groups]` condition can select either or both users:

| Condition `values` | Allowed users when the policy selects backend |
|---|---|
| `[tracing-users]` | Both |
| `[subscription-basic]` | Alice |
| `[subscription-premium]` (current file) | Bob |
| `[subscription-basic, subscription-premium]` | Either tier (OR) |

To require the shared group **and** a specific tier, add a second `when` condition
for that tier; separate conditions are ANDed. To assign different paths or
methods to the tiers, use separate rules with the appropriate `to` restrictions.
If you also keep a shared-group rule without path or method restrictions, both
users will still be allowed to access every backend path.

Audience identifies the target application, not the user's subscription. Keep
`aud: distributed-tracing` for both users. Different audiences would require
different OAuth clients (or cross-client audience configuration); they are not
per-user permissions in Dex's local password database.

## 1. Configure the two users and deploy Dex

Run commands from the repository root. Requirements: the base workshop
prerequisites, a default StorageClass, `oc` logged in to your target cluster, `openssl`,
`htpasswd`, `curl`, `jq`, and `python3`. The credential, token, and verification
helpers use `oc -n distributed-tracing` with the current context. Select your
target cluster first and check it with `oc config current-context`.

Edit `k8s/dex/config.yaml` to change names, email addresses, or group memberships.
The group-based policy does not need updating when a user's `userID` changes.
Passwords and the OAuth client secret are supplied through a Secret, not committed
to the repository.

```bash
oc -n distributed-tracing apply -f k8s/namespace.yml
# Prompts twice for each user's password and generates a random client secret.
bash k8s/dex/create-credentials.sh
oc -n distributed-tracing apply -k k8s/dex
oc -n distributed-tracing wait --for=condition=Ready certificate/dex-ca certificate/dex-tls --timeout=120s
oc -n distributed-tracing rollout status deployment/dex --timeout=180s
```

Dex uses a single replica and persistent SQLite storage to retain its signing
keys across pod restarts. OpenShift assigns the UID and volume group through its
SCC; on plain Kubernetes, set a numeric `runAsUser` and a writable volume group
in the pod security context (for example, `runAsUser: 1001` and `fsGroup: 1001`).
Sidecar injection is disabled for Dex so Istiod can fetch
its JWKS directly over HTTPS. Dex's certificate has the service DNS name as a
SAN; no public Route or additional external DNS is needed.

The [local password grant](https://dexidp.io/docs/connectors/local/) is enabled
for this CLI workshop. The helpers read passwords interactively. If you rerun
`create-credentials.sh`, it rotates both passwords and the client secret; run
`oc -n distributed-tracing rollout restart deployment/dex` afterward.

## 2. Configure Istio JWKS CA trust

Follow the [Istio JWKS CA instructions](../../cluster/README.md) to export
`dex-ca.crt`, preserve existing trusted CAs, and update only
`spec.values.pilot.jwksResolverExtraRootCA` on your Istio CR. Restart Istiod after
the operator reconciles the CA bundle so its JWKS resolver loads the new trust.
The token helper below uses the exported `dex-ca.crt` for TLS verification.

Repeat the trust update when the Dex CA is renewed or replaced. Leaf certificate
renewal uses the same CA; restart Dex after renewal to load the new certificate
if the running version does not reload it automatically.

## 3. Obtain one token per user

In a separate terminal:

```bash
oc -n distributed-tracing port-forward svc/dex 5556:5556
```

In the original terminal, request each token with that user's password:

```bash
TOKEN_ALICE=$(bash k8s/dex/get-token.sh alice@example.com)
TOKEN_BOB=$(bash k8s/dex/get-token.sh bob@example.com)
```

The helper uses `dex-ca.crt` and preserves the service hostname for TLS validation
while connecting through the port forward. Set `DEX_CA_FILE` or `DEX_LOCAL_PORT`
to override the local CA path or forwarded port. It returns the signed **`id_token`**
for Istio and requests `scope=openid email profile groups`. The `groups` scope is
required for group claims. Run it again when a token expires.

To inspect the claims locally (decoding alone does not verify a signature):

```bash
for token in "$TOKEN_ALICE" "$TOKEN_BOB"; do
  printf '%s' "$token" | python3 -c 'import base64,json,sys; p=sys.stdin.read().split(".")[1]; c=json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4))); print({k:c.get(k) for k in ("iss","sub","aud","email","groups","exp")})'
done
```

After changing groups, reapply `k8s/dex`, wait for `deployment/dex` to roll out,
restart the port-forward, and request fresh tokens. Existing tokens keep their
original claims until they expire. Once authorization is enabled, additional Dex
users must belong to the group accepted by the policy.

## 4. Enable the AuthorizationPolicy for the OIDC use case

Complete the CA trust setup and obtain tokens first. In
[`k8s/oidc/authorization-policy.yml`](../oidc/authorization-policy.yml), change
only the selector's `version` from `v1` to `v2` to match the deployed backend:

```yaml
spec:
  selector:
    matchLabels:
      app: backend
      version: v2
```

Keep the rest of the policy, including `action: ALLOW`, the Dex issuer principal,
and the group condition. With the current `subscription-premium` condition,
Bob is allowed and Alice is denied. To allow both users, change the existing
rule's `when` condition to:

```yaml
when:
- key: request.auth.claims[groups]
  values:
  - tracing-users
```

Apply the policies after editing the file:

```bash
oc -n distributed-tracing apply -k k8s/oidc
```

`RequestAuthentication` already selects `app: backend`; its selector needs no
change. The AuthorizationPolicy selector matches pod labels, and applying the
updated policy takes effect without restarting the backend. `overlays/oidc` includes the
same policy file and does not enable enforcement automatically.

Expected backend responses, assuming no other authorization policies affect it:

| Request | Default `version: v1` selector | `version: v2`, `subscription-premium` | `version: v2`, `tracing-users` |
|---|---|---|---|
| No token | 200 | 403 | 403 |
| Fresh Alice token | 200 | 403 | 200 |
| Fresh Bob token | 200 | 200 | 200 |
| Malformed or expired token | 401 | 401 | 401 |

All frontend-to-backend chain hops must forward the `Authorization` header.
The repository's `app.py` forwards incoming headers. Add
`-H "Authorization: Bearer ${TOKEN_BOB}"` to the README's curl examples for the
premium-only exercise; Alice's token also works when `tracing-users` is allowed.
The UI remains accessible, but a chain request needs an allowed token to reach
backend. These policies do not add a browser login flow.

## 5. Verify OIDC enforcement

Run these checks after changing the selector to `version: v2`. The helper reads
Dex's public CA, fetches the JWKS over verified HTTPS, compares it with the
backend proxy's loaded JWKS, and checks responses from the existing meshed
frontend pod. It uses Python because the application image does not contain
`curl`. Port-forwarding straight into backend would bypass its inbound Istio
policy.

```bash
# TLS/JWKS, missing token (403), and malformed token (401):
python3 k8s/dex/check-auth.py

# Current subscription-premium rule: Bob must reach backend and the full chain.
umask 077
printf '%s' "$TOKEN_BOB" > dex-bob.token
python3 k8s/dex/check-auth.py dex-bob.token
```

If you changed the group condition to `tracing-users`, test both users:

```bash
umask 077
printf '%s' "$TOKEN_ALICE" > dex-alice.token
printf '%s' "$TOKEN_BOB" > dex-bob.token
python3 k8s/dex/check-auth.py dex-alice.token dex-bob.token
```

The helper expects every supplied token to be allowed. Under the premium-only
rule, supplying Alice's token reports a failed check with HTTP 403, as expected
for her subscription. Under the default `version: v1` selector, the missing-token
check reports a failure because backend allows that request; the helper is for
the OIDC exercise.

The token files are ignored by Git. The helper sends tokens through standard
input to `oc exec`; tokens are not printed or passed as command arguments.
The chain test also checks that the response reached backend, because frontend
can return HTTP 200 with a nested downstream error.

An expired token or wrong audience should return 401; a valid Dex token without
the required group should return 403 when authorization is enabled. Existing
ALLOW policies selecting this backend are additive. Review other policies if an
unexpected identity is allowed. See [Istio authorization policy evaluation](https://istio.io/latest/docs/reference/config/security/authorization-policy/).
Check Istiod logs for certificate/JWKS errors if valid users receive 401.

## 6. Restore the default workflow

Set `spec.selector.matchLabels.version` back to `v1` in
`k8s/oidc/authorization-policy.yml`, then reapply:

```bash
oc -n distributed-tracing apply -k k8s/oidc
```

The current `v2` backend can again accept requests without a token. The policy
still protects any matching `v1` backend pods. For the default workflow, omit the
Authorization header; `RequestAuthentication` continues to reject invalid tokens.
