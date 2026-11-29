# Configure Istio JWKS CA trust

Set `spec.values.pilot.jwksResolverExtraRootCA` on your Sail/Service Mesh `Istio`
CR so Istiod trusts the CA that signs Dex's HTTPS certificate. This setting
applies when Istiod fetches the JWKS; it does not configure Envoy's remote
JWKS fetcher.

Run these commands from the repository root after deploying Dex. They use the
current `oc` context and require `jq`. Set `istio_name` to your Istio CR's name:

```bash
oc config current-context
istio_name=default
```

## 1. Export the Dex CA

```bash
oc -n distributed-tracing get secret dex-ca \
  -o 'jsonpath={.data.tls\.crt}' | base64 --decode > dex-ca.crt
openssl x509 -in dex-ca.crt -noout -subject -issuer -dates
```

Use this public CA certificate for HTTPS trust. Dex publishes its separate JWT
signing keys at `/dex/keys`.

## 2. Update only the JWKS CA field

Preserve the existing trusted CAs when adding the Dex CA:

```bash
oc get istio "$istio_name" \
  -o 'jsonpath={.spec.values.pilot.jwksResolverExtraRootCA}' > jwks-resolver-ca.pem
printf '\n' >> jwks-resolver-ca.pem
cat dex-ca.crt >> jwks-resolver-ca.pem
```

Review `jwks-resolver-ca.pem`, then apply a merge patch containing only
`spec.values.pilot.jwksResolverExtraRootCA`:

```bash
oc patch istio "$istio_name" --type=merge --patch "$(
  jq -n --rawfile ca jwks-resolver-ca.pem \
    '{spec: {values: {pilot: {jwksResolverExtraRootCA: $ca}}}}'
)"
```

The field contains PEM text, including the `BEGIN CERTIFICATE` and
`END CERTIFICATE` lines. When rotating a CA, update the bundle to contain the
certificates that should remain trusted. The application Kustomizations do not
apply an Istio CR; this update is a separate setup step.

## 3. Reload the JWKS trust bundle

Wait for the operator to reconcile the updated CA bundle, then restart Istiod.
Its JWKS resolver loads CA certificates at startup. Set the namespace and
Deployment name to match your control plane:

```bash
istiod_namespace=istio-system
istiod_deployment=istiod
oc -n "$istiod_namespace" rollout restart deployment/"$istiod_deployment"
oc -n "$istiod_namespace" rollout status deployment/"$istiod_deployment" --timeout=180s
```

After [enabling OIDC authorization](../k8s/dex/README.md#4-enable-the-authorizationpolicy-for-the-oidc-use-case),
verify HTTPS trust and the signing keys loaded by the backend proxy. This helper
also expects requests without a token to be rejected, so run it with the
AuthorizationPolicy selecting the deployed backend:

```bash
python3 k8s/dex/check-auth.py
```

Continue with [Dex token generation and authentication checks](../k8s/dex/README.md).
