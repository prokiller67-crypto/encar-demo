#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
printf '[acceptance] Started on the server; this run does not depend on SSH.\n'
if [ ! -s deploy/server/proxy.env ]; then
  echo "Server proxy configuration is pending. No live run started." >&2
  exit 1
fi
encar() {
  local action="$1" job code=0 elapsed=0
  printf '[start] %s\n' "$action"
  # Docker must not consume the remaining SSH script from standard input.
  python3 -u deploy/server/manage.py "$@" </dev/null &
  job=$!
  while kill -0 "$job" 2>/dev/null; do
    sleep 1
    elapsed=$((elapsed + 1))
    if [ "$((elapsed % 15))" -eq 0 ] && kill -0 "$job" 2>/dev/null; then
      printf '[working] %s: %ss elapsed; waiting for the result...\n' "$action" "$elapsed"
    fi
  done
  wait "$job" || code=$?
  if [ "$code" -ne 0 ]; then
    printf '[failed] %s (exit %s). Existing data and checkpoints are retained.\n' "$action" "$code" >&2
    return "$code"
  fi
  printf '[ok] %s\n' "$action"
}
printf '[1/6] Checking source access through the server proxy.\n'
encar check-source
printf '[2/6] Checking whether an acceptance baseline already exists.\n'
baseline=$(python3 - <<'PY'
from deploy.server import manage
base, env, _ = manage.compose(manage.SERVER / '.env', 'encar')
result = manage.execute(base, env, 'run', '--rm', '-T', '--no-deps', '--pull', 'never', '--entrypoint', 'python',
                        'runner', '-c', "import json; from pathlib import Path; p=Path('/state/refresh.json'); cycle=json.loads(p.read_text()) if p.exists() else {}; print('present' if Path('/state/acceptance-before.json').exists() else 'completed' if cycle.get('complete') else 'absent')",
                        capture_output=True, text=True)
print(result.stdout.strip())
PY
)
if [ "$baseline" = absent ]; then
  printf '[3/6] Importing up to 100 cars, then saving the baseline. This can take several minutes.\n'
  encar refresh
  encar freeze
elif [ "$baseline" = completed ]; then
  printf '[3/6] Completed first cycle retained; saving its available cars as the baseline.\n'
  encar freeze
elif [ "$baseline" = present ]; then
  printf '[3/6] Existing baseline retained; continuing with the same cars.\n'
else
  echo 'Could not determine the acceptance state; stopped without collecting.' >&2
  exit 1
fi
printf '[4/6] Refreshing the same cars again. This can take several minutes.\n'
encar refresh-same
printf '[5/6] Verifying the two cycles.\n'
encar verify
printf '[6/6] Saving acceptance evidence and reading final status.\n'
encar evidence --output "deploy/server/generated/acceptance-$(date -u +%Y%m%dT%H%M%SZ).json"
encar status
printf '[acceptance] PASS: both cycles and verification completed.\n'
