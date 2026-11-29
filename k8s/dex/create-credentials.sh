#!/usr/bin/env bash
# Store only password hashes and the client secret in Kubernetes.
# Uses the current oc context and namespace distributed-tracing.
set -euo pipefail
umask 077

for tool in oc htpasswd openssl; do
  command -v "$tool" >/dev/null || { echo "Missing command: $tool" >&2; exit 1; }
done

credentials_dir=$(mktemp -d)
trap 'rm -rf "$credentials_dir"' EXIT

echo 'Choose a password for alice@example.com:' >&2
htpasswd -nBC 10 alice | cut -d: -f2 | tr -d '\n' > "$credentials_dir/alice-hash"
echo 'Choose a password for bob@example.com:' >&2
htpasswd -nBC 10 bob | cut -d: -f2 | tr -d '\n' > "$credentials_dir/bob-hash"
openssl rand -hex 32 | tr -d '\n' > "$credentials_dir/client-secret"

oc -n distributed-tracing create secret generic dex-credentials \
  --from-file=DEX_CLIENT_SECRET="$credentials_dir/client-secret" \
  --from-file=DEX_ALICE_PASSWORD_HASH="$credentials_dir/alice-hash" \
  --from-file=DEX_BOB_PASSWORD_HASH="$credentials_dir/bob-hash" \
  --dry-run=client -o yaml |
  oc -n distributed-tracing apply -f -

echo 'Credentials saved. If Dex is already running, restart deployment/dex to load them.' >&2
