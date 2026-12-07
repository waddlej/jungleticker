#!/usr/bin/env fish
# Enable (or disable) Google OAuth2 on sound-player in Minikube by reading
# Google's downloaded client_secret_*.json file.
#
# Usage:
#   ./scripts/enable-oauth-minikube.fish path/to/client_secret.json [allowed_emails]
#   ./scripts/enable-oauth-minikube.fish --disable

set -l script_dir (dirname (status filename))

if test (count $argv) -lt 1
    echo "Usage:" >&2
    echo "  ./scripts/enable-oauth-minikube.fish <client_secret.json> [email1,email2]" >&2
    echo "  ./scripts/enable-oauth-minikube.fish --disable" >&2
    exit 1
end

if test "$argv[1]" = "--disable"
    echo "Disabling Google OAuth2 on deployment/sound-player..."
    kubectl set env deployment/sound-player \
        GOOGLE_CLIENT_ID="" \
        GOOGLE_CLIENT_SECRET="" \
        OAUTH_REDIRECT_URI="" \
        SESSION_SECRET_KEY="" \
        ALLOWED_EMAILS=""
    kubectl rollout status deployment/sound-player
    "$script_dir/port-forward.fish" sound-player
    exit 0
end

set -l secret_file $argv[1]
if not test -f "$secret_file"
    echo "Error: file not found: $secret_file" >&2
    exit 1
end

set -l allowed_emails ""
if test (count $argv) -ge 2
    set allowed_emails $argv[2]
end

set -l creds (python3 -c '
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
block = data.get("web") or data.get("installed") or {}
cid = block.get("client_id", "")
csec = block.get("client_secret", "")
if not cid or not csec:
    sys.exit("Missing client_id or client_secret in JSON file")
print(cid)
print(csec)
' "$secret_file")

if test $status -ne 0; or test (count $creds) -lt 2
    echo "Error: could not parse client_id and client_secret from $secret_file" >&2
    exit 1
end

set -l client_id $creds[1]
set -l client_secret $creds[2]
set -l session_key (python3 -c "import secrets; print(secrets.token_hex(32))")

echo "Configuring Google OAuth2 on deployment/sound-player (redirect: http://localhost:8004/auth/callback)..."
kubectl set env deployment/sound-player \
    GOOGLE_CLIENT_ID="$client_id" \
    GOOGLE_CLIENT_SECRET="$client_secret" \
    OAUTH_REDIRECT_URI="http://localhost:8004/auth/callback" \
    SESSION_SECRET_KEY="$session_key" \
    ALLOWED_EMAILS="$allowed_emails"

kubectl rollout status deployment/sound-player
"$script_dir/port-forward.fish" sound-player
echo "OAuth2 enabled! Open http://localhost:8004 to sign in with Google."
