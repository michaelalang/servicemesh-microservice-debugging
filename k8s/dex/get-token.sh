#!/usr/bin/env bash
# Run oc -n distributed-tracing port-forward svc/dex 5556:5556 first.
# Uses the current oc context; keep the port-forward on the same cluster.
# Prints only the ID token to stdout, suitable for TOKEN=$(bash ... EMAIL).
set -euo pipefail
umask 077

if [[ $# != 1 ]]; then
  echo "Usage: $0 EMAIL (alice@example.com or bob@example.com)" >&2
  exit 1
fi

ca_file=${DEX_CA_FILE:-dex-ca.crt}
local_port=${DEX_LOCAL_PORT:-5556}
issuer_host=dex.distributed-tracing.svc.cluster.local
[[ -s "$ca_file" ]] || { echo "Export the Dex CA to $ca_file first (see README)." >&2; exit 1; }

credentials_dir=$(mktemp -d)
trap 'rm -rf "$credentials_dir"' EXIT
oc -n distributed-tracing get secret dex-credentials \
  -o 'jsonpath={.data.DEX_CLIENT_SECRET}' | base64 --decode > "$credentials_dir/client-secret"
[[ -s "$credentials_dir/client-secret" ]] || { echo 'Missing Dex client secret.' >&2; exit 1; }

read -r -s -p "Password for $1: " dex_password
printf '\n' >&2
printf '%s' "$dex_password" > "$credentials_dir/password"
unset dex_password

# --connect-to preserves the issuer hostname for TLS/SNI verification while
# connecting through localhost. Passwords and the client secret stay out of argv.
curl --fail-with-body --silent --show-error --connect-timeout 10 --max-time 30 \
  --cacert "$ca_file" --noproxy "$issuer_host" \
  --connect-to "$issuer_host:5556:127.0.0.1:$local_port" \
  --data-urlencode 'grant_type=password' \
  --data-urlencode 'scope=openid email profile groups' \
  --data-urlencode 'client_id=distributed-tracing' \
  --data-urlencode "client_secret@$credentials_dir/client-secret" \
  --data-urlencode "username=$1" \
  --data-urlencode "password@$credentials_dir/password" \
  "https://$issuer_host:5556/dex/token" |
  jq -er '.id_token | select(type == "string" and length > 0)'
