#!/usr/bin/env python3
"""Check backend JWT enforcement and the full chain using existing meshed pods.

Usage: python3 k8s/dex/check-auth.py [TOKEN_FILE ...]
Tokens are passed through stdin to oc exec, never command-line arguments.
With no token files, checks TLS/JWKS and missing/invalid token rejection.
Uses the current oc context and namespace distributed-tracing.
"""

import base64
import json
from pathlib import Path
import subprocess
import sys
import time


REMOTE_CHECK = r'''
import json
import ssl
import sys
import urllib.error
import urllib.request

inputs = json.load(sys.stdin)
tokens = inputs["tokens"]
opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPSHandler(context=ssl.create_default_context(cadata=inputs["ca"])),
)
with opener.open("https://dex.distributed-tracing.svc.cluster.local:5556/dex/keys", timeout=10) as response:
    jwks = json.load(response)

def check(label, url, expected, token=None, payload=None):
    headers = {}
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with opener.open(request, timeout=45) as response:
            status = response.status
            if payload is not None:
                result = json.load(response)
                # Confirm a successful chain actually reached backend.
                while isinstance(result, dict) and isinstance(result.get("downstream"), dict):
                    result = result["downstream"]
                if not isinstance(result, dict) or result.get("service") != "backend":
                    return {"check": label, "status": status, "expected": expected,
                            "ok": False, "error": "chain did not reach backend"}
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        return {"check": label, "ok": False, "error": type(error).__name__}
    return {"check": label, "status": status, "expected": expected,
            "ok": status == expected}

results = [
    check("backend without token", "http://backend:8080/api/meta", 403),
    check("backend with malformed token", "http://backend:8080/api/meta", 401, "invalid"),
]
for index, token in enumerate(tokens, start=1):
    results.append(check(f"token {index}: backend", "http://backend:8080/api/meta", 200, token))
    results.append(check(f"token {index}: full chain", "http://frontend:8080/api/chain", 200,
                         token, {"fault_service": "none", "delay_service": "none"}))
print(json.dumps({"jwks": jwks, "results": results}))
'''


OC = ["oc", "-n", "distributed-tracing"]


def jwt_providers(config):
    if isinstance(config, dict):
        if config.get("name") == "envoy.filters.http.jwt_authn" and "typed_config" in config:
            yield from config["typed_config"].get("providers", {}).values()
        for value in config.values():
            yield from jwt_providers(value)
    elif isinstance(config, list):
        for value in config:
            yield from jwt_providers(value)


def main():
    tokens = []
    for index, name in enumerate(sys.argv[1:], start=1):
        token = Path(name).read_text().strip()
        if len(token.split(".")) != 3:
            raise ValueError(f"{name}: expected an ID token, without the Bearer prefix")
        # Diagnostic only: Istio still verifies the signature and all claims.
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if isinstance(claims.get("exp"), (int, float)) and claims["exp"] <= time.time():
            print(f"Token {index} is expired according to its exp claim; obtain a fresh token.",
                  flush=True)
        tokens.append(token)
    ca = subprocess.run(
        OC + ["get", "secret", "dex-ca", "-o", r"jsonpath={.data.tls\.crt}"],
        text=True, capture_output=True, check=True, timeout=30,
    )
    inputs = {"tokens": tokens, "ca": base64.b64decode(ca.stdout).decode()}
    result = subprocess.run(
        OC + ["exec", "-i",
         "deployment/frontend", "-c", "frontend", "--", "python3", "-c", REMOTE_CHECK],
        input=json.dumps(inputs), text=True, capture_output=True, timeout=60 + 100 * len(tokens),
        check=True,
    )
    response = json.loads(result.stdout)
    config = subprocess.run(
        OC + ["exec", "deployment/backend", "-c", "istio-proxy", "--",
              "pilot-agent", "request", "GET", "config_dump"],
        text=True, capture_output=True, check=True, timeout=30,
    )
    providers = [p for p in jwt_providers(json.loads(config.stdout))
                 if p.get("issuer") == "https://dex.distributed-tracing.svc.cluster.local:5556/dex"]
    published_keys = {json.dumps(k, sort_keys=True) for k in response["jwks"]["keys"]}
    jwks_ok = bool(providers) and bool(published_keys)
    for provider in providers:
        loaded = json.loads(provider.get("local_jwks", {}).get("inline_string", "{}"))
        loaded_keys = {json.dumps(k, sort_keys=True) for k in loaded.get("keys", [])}
        jwks_ok = jwks_ok and published_keys <= loaded_keys
    print(f"{'PASS' if jwks_ok else 'FAIL'} backend JWKS matches verified Dex HTTPS keys")
    if not jwks_ok:
        print("Check Istiod's JWKS CA trust and restart Istiod after changing its CA bundle.")
    results = response["results"]
    for check in results:
        detail = (f"HTTP {check['status']} (expected {check['expected']})"
                  if "status" in check else check["error"])
        if "error" in check and "status" in check:
            detail += ": " + check["error"]
        print(f"{'PASS' if check['ok'] else 'FAIL'} {check['check']}: {detail}")
    if not tokens:
        print("No token files supplied; authenticated backend and full-chain checks were not run.")
    return 0 if jwks_ok and all(check["ok"] for check in results) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        # Do not print subprocess input or response bodies, which may contain tokens.
        print(f"Authentication check failed: {type(error).__name__}", file=sys.stderr)
        sys.exit(1)
