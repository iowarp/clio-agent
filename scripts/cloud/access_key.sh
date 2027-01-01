# Source this: `curl` then carries the access key of the CLIO on AGENT_PORT (default 8787).
CLIO_KEY="${CLIO_GACT_BEARER_TOKEN:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." &&
  uv run --no-sync python -m clio_agent.local_api token --port "${AGENT_PORT:-8787}" 2>/dev/null)}"
curl() { command curl ${CLIO_KEY:+-H "Authorization: Bearer $CLIO_KEY"} "$@"; }
