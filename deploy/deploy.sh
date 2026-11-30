#!/usr/bin/env bash
# One-command deploy of the Domo Migration Accelerator into a Databricks
# workspace (AWS or Azure). Wraps the bundle in databricks.yml and does the
# few steps a bundle can't:
#   1. creates the secret scope + Domo credential secrets the apps reference
#   2. databricks bundle deploy   (Lakebase instance + console app)
#   3. registers the console app's service principal as a Lakebase login role
#      (identity federation needs membership_role=DATABRICKS_SUPERUSER, which a
#      bundle database resource does not grant)
#   4. databricks bundle run      (starts the console with the bundle's env)
#   5. (--with-mcp) deploys the optional MCP app from its own synced folder,
#      attached to the same Lakebase instance and reading the stored Domo snapshot
#
# Re-run any time: every step is idempotent.
#
# Usage:
#   ./deploy/deploy.sh -p <cli-profile> [-t dev|prod] [--live --instance <domo-subdomain>]
#                      [--set-creds] [--with-mcp] [--scope <secret-scope>] [--llm <endpoint>]
#
#   (default)      demo mode: the built-in demo tenant. Connect your Domo later
#                  in the console (Connect step: instance + ONE access token).
#   --live         start on your Domo tenant; prompts for the access token
#   --instance     Domo instance subdomain, e.g. "acme" for acme.domo.com
#   --oauth        also prompt for an OAuth client ID/secret (legacy; optional)
#   --set-creds    re-prompt for the credentials (rotate / replace placeholders)
#   --llm          model serving endpoint for LLM recommendations (default databricks-claude-sonnet-5)
#   --with-mcp     also deploy the MCP app (name mcp-<console name>, for Genie Code / Claude Code);
#                  it reads the console's Lakebase record, so no Domo credentials of its own
#
# Requires: Databricks CLI >= 0.270 authenticated to the target workspace
# (databricks auth login --host <workspace-url> --profile <name>), and jq.
set -euo pipefail

PROFILE="" TARGET="dev" PROVIDER="demo" INSTANCE="none" SCOPE="domo-migration"
SET_CREDS=0 WITH_MCP=0 LLM="" OAUTH=0

usage() { sed -n '2,32p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    -p|--profile)  PROFILE="$2"; shift 2 ;;
    -t|--target)   TARGET="$2"; shift 2 ;;
    --live)        PROVIDER="live"; shift ;;
    --instance)    INSTANCE="$2"; shift 2 ;;
    --scope)       SCOPE="$2"; shift 2 ;;
    --set-creds)   SET_CREDS=1; shift ;;
    --oauth)       OAUTH=1; shift ;;
    --llm)         LLM="$2"; shift 2 ;;
    --with-mcp)    WITH_MCP=1; shift ;;
    -h|--help)     usage 0 ;;
    *) echo "Unknown option: $1" >&2; usage 1 ;;
  esac
done
[[ -n "$PROFILE" ]] || { echo "ERROR: -p <cli-profile> is required." >&2; usage 1; }
command -v jq >/dev/null || { echo "ERROR: jq is required." >&2; exit 1; }
if [[ "$PROVIDER" == "live" && "$INSTANCE" == "none" ]]; then
  echo "ERROR: --live needs --instance <domo-subdomain> (the access token is per instance)." >&2
  exit 1
fi

cd "$(dirname "$0")/.."
DB=(databricks -p "$PROFILE")
VARS=(-t "$TARGET" --var "domo_provider=$PROVIDER" --var "secret_scope=$SCOPE" --var "domo_instance=$INSTANCE")
[[ -n "$LLM" ]] && VARS+=(--var "llm_endpoint=$LLM")

step() { printf '\n==> %s\n' "$*"; }

# --- 1. secrets ----------------------------------------------------------------
step "Secret scope '$SCOPE' + Domo credentials"
if ! "${DB[@]}" secrets list-scopes -o json | jq -e --arg s "$SCOPE" '.[]? | select(.name==$s)' >/dev/null; then
  "${DB[@]}" secrets create-scope "$SCOPE"
  echo "created scope $SCOPE"
fi
existing=$("${DB[@]}" secrets list-secrets "$SCOPE" -o json | jq -r '.[]?.key')
put_secret() {  # key, prompt, [ask=1]
  local key="$1" prompt="$2" ask="${3:-1}" val=""
  local have=0; grep -qx "$key" <<<"$existing" && have=1
  # A demo-mode placeholder doesn't count as a real credential in live mode.
  if [[ $have -eq 1 && "$PROVIDER" == "live" ]]; then
    local cur; cur=$("${DB[@]}" secrets get-secret "$SCOPE" "$key" -o json 2>/dev/null | jq -r '.value // empty' | base64 --decode 2>/dev/null || true)
    [[ "$cur" == "not-set" ]] && have=0
  fi
  if [[ "$PROVIDER" == "live" && $ask -eq 1 && ( $SET_CREDS -eq 1 || $have -eq 0 ) ]]; then
    read -r -s -p "$prompt: " val; echo
    [[ -n "$val" ]] || val="not-set"
  elif [[ $have -eq 1 && $SET_CREDS -eq 0 ]]; then
    echo "  $key: kept existing"; return
  else
    val="not-set"   # placeholder so the app's secret resource resolves in demo mode
  fi
  "${DB[@]}" secrets put-secret "$SCOPE" "$key" --string-value "$val"
  echo "  $key: set"
}
# One access token reads everything; the OAuth client is optional (--oauth).
put_secret domo-developer-token "Domo access token (Admin > Authentication > Access Tokens)"
put_secret domo-client-id       "Domo API client ID (optional)"     "$OAUTH"
put_secret domo-client-secret   "Domo API client secret (optional)" "$OAUTH"

# --- 2. bundle deploy -----------------------------------------------------------
step "databricks bundle deploy (${TARGET})"
"${DB[@]}" bundle deploy "${VARS[@]}"

summary=$("${DB[@]}" bundle summary "${VARS[@]}" -o json)
APP=$(jq -r '.resources.apps.console.name' <<<"$summary")
INST=$(jq -r '.resources.database_instances.lakebase.name' <<<"$summary")

# --- 3. Lakebase login role for the console app's service principal --------------
step "Lakebase role for $APP on $INST"
for _ in $(seq 1 60); do
  state=$("${DB[@]}" database get-database-instance "$INST" -o json | jq -r '.state')
  [[ "$state" == "AVAILABLE" ]] && break
  echo "  instance state: $state (waiting)"; sleep 10
done
# Federated login role for an app's service principal (shared by console + MCP).
ensure_role() {  # app name
  local sp role
  sp=$("${DB[@]}" apps get "$1" -o json | jq -r '.service_principal_client_id')
  role=$("${DB[@]}" api get "/api/2.0/database/instances/$INST/roles/$sp" 2>/dev/null || true)
  if [[ "$(jq -r '.membership_role // empty' <<<"$role" 2>/dev/null)" == "DATABRICKS_SUPERUSER" ]]; then
    echo "  role $sp ($1) already federated"
  else
    # A plain role (e.g. created by the app's database resource) blocks OAuth
    # login; replace it with a federated one.
    [[ -n "$role" ]] && "${DB[@]}" api delete "/api/2.0/database/instances/$INST/roles/$sp" >/dev/null 2>&1 || true
    "${DB[@]}" api post "/api/2.0/database/instances/$INST/roles" --json \
      "{\"name\":\"$sp\",\"identity_type\":\"SERVICE_PRINCIPAL\",\"membership_role\":\"DATABRICKS_SUPERUSER\"}" >/dev/null
    echo "  role $sp ($1) created (DATABRICKS_SUPERUSER)"
  fi
}
ensure_role "$APP"

# Let the console save a Domo access token pasted on the Connect step (it
# writes the same secret key its secret resource injects at start).
CONSOLE_SP=$("${DB[@]}" apps get "$APP" -o json | jq -r '.service_principal_client_id')
"${DB[@]}" secrets put-acl "$SCOPE" "$CONSOLE_SP" WRITE >/dev/null
echo "  $APP can write Domo credentials to scope $SCOPE"

# --- 4. start the console (bundle run applies the bundle's env; plain `apps deploy` would not)
step "Starting $APP"
"${DB[@]}" bundle run console "${VARS[@]}"

# --- 5. optional MCP app ----------------------------------------------------------
# The MCP server reads the migration record from the SAME Lakebase instance as
# the console: the Domo snapshot each console scan saves, plus every decision,
# mapping and build status. It runs in snapshot mode, so it holds no Domo
# credentials of its own; refresh it by re-scanning in the console.
if [[ $WITH_MCP -eq 1 ]]; then
  MCP="mcp-${APP#mcp-}"; MCP="${MCP:0:30}"
  ME=$("${DB[@]}" current-user me -o json | jq -r '.userName')
  WS="/Workspace/Users/$ME/$MCP"
  step "MCP app $MCP (source $WS, Lakebase $INST, snapshot mode)"
  spec=$(printf '{"name":"%s","description":"Domo migration accelerator MCP server (reads the Lakebase migration record)","resources":[{"name":"lakebase","database":{"instance_name":"%s","database_name":"databricks_postgres","permission":"CAN_CONNECT_AND_CREATE"}}]}' \
    "$MCP" "$INST")
  if "${DB[@]}" apps get "$MCP" >/dev/null 2>&1; then
    "${DB[@]}" apps update "$MCP" --json "$spec" >/dev/null
  else
    "${DB[@]}" apps create --json "$spec" >/dev/null
  fi
  # Attaching the database resource can create a plain role; (re)federate it.
  ensure_role "$MCP"
  "${DB[@]}" sync . "$WS" --full --exclude .venv --exclude .git --exclude __pycache__ \
    --exclude generated --exclude .pytest_cache --exclude out >/dev/null
  tmp=$(mktemp)
  cat > "$tmp" <<YAML
command: ["python", "-m", "pseudo_domo_mcp.server"]
env:
  - {name: PSEUDO_DOMO_TRANSPORT, value: "http"}
  - {name: PORT, value: "8000"}
  - {name: PSEUDO_DOMO_PROVIDER, value: "snapshot"}
  - {name: PSEUDO_DOMO_STORE_BACKEND, value: "lakebase"}
  - {name: PSEUDO_DOMO_LAKEBASE_INSTANCE, value: "$INST"}
YAML
  "${DB[@]}" workspace import "$WS/app.yaml" --file "$tmp" --format RAW --overwrite
  rm -f "$tmp"
  "${DB[@]}" apps deploy "$MCP" --source-code-path "$WS" >/dev/null
fi

URL=$("${DB[@]}" apps get "$APP" -o json | jq -r '.url')
step "Done"
echo "Console: $URL   (provider: $PROVIDER)"
if [[ $WITH_MCP -eq 1 ]]; then echo "MCP:     $("${DB[@]}" apps get "$MCP" -o json | jq -r '.url')/mcp"; fi
