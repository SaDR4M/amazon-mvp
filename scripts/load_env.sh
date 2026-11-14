# Shared .env loader for shell entrypoints.
# Existing process environment wins over .env values.
# Values containing spaces must be quoted in .env.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -f "$ROOT/.env" ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      ''|\#*) continue ;;
    esac
    key="${line%%=*}"
    # Only export if the variable is not already present in the environment.
    if [ -z "${!key+x}" ]; then
      export "$line"
    fi
  done < "$ROOT/.env"
fi
