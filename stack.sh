#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
COMPOSE_FILE="${SCRIPT_DIR}/docker-compose.yml"
ENV_FILE="${SCRIPT_DIR}/.env"

if [[ ! -f "${ENV_FILE}" ]]; then
  ENV_FILE="${SCRIPT_DIR}/.env.example"
fi

load_env_file() {
  set -a
  # shellcheck disable=SC1090
  source "${ENV_FILE}"
  set +a
}

is_embedded_bitcoind_enabled() {
  load_env_file
  case "${EMBEDDED_BITCOIND_ENABLED:-true}" in
    0|false|False|FALSE|no|NO)
      return 1
      ;;
    *)
      return 0
      ;;
  esac
}

stack_services() {
  if is_embedded_bitcoind_enabled; then
    printf '%s\n' bitcoind mapper maxmind-updater prometheus autoheal grafana
  else
    printf '%s\n' mapper maxmind-updater prometheus autoheal grafana
  fi
}

compose() {
  docker compose \
    --project-directory "${SCRIPT_DIR}" \
    --env-file "${ENV_FILE}" \
    -f "${COMPOSE_FILE}" \
    "$@"
}

usage() {
  cat <<'EOF'
Usage: ./stack.sh [command]

Commands:
  up               Build and start the stack (embedded or external-node mode)
  down             Stop the stack (data is preserved)
  upgrade          Rebuild image and restart — safe upgrade, no data loss
                   Flags: --reset-trades [--yes]
  restart          Restart containers without rebuild
  fresh            Full teardown and rebuild (NAMED VOLUMES LOST — see UPGRADING.md)
  backup           Copy all persistent data to ./backups/YYYYMMDD-HHMMSS/
  restore <path>   Restore from a backup directory
  collect          Trigger an immediate collection cycle
  maxmind-refresh  Refresh local MaxMind databases
  ps               Show container status
  logs             Show stack logs
  help             Show this help
EOF
}

reset_trades_table() {
  local db_path="${SCRIPT_DIR}/data/network_map.sqlite3"

  if [[ ! -f "${db_path}" ]]; then
    echo "Trades reset skipped — database not found at ${db_path}"
    return 0
  fi

  python3 - "${db_path}" <<'PY'
import sqlite3
import sys

db_path = sys.argv[1]
conn = sqlite3.connect(db_path)
try:
    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='trades'")
    if cur.fetchone() is None:
        print("Trades reset skipped — table 'trades' not found")
        sys.exit(0)

    cur.execute("SELECT COUNT(*) FROM trades")
    row_count = int(cur.fetchone()[0])
    cur.execute("DELETE FROM trades")
    conn.commit()
    print(f"Trades reset complete — removed {row_count} row(s)")
finally:
    conn.close()
PY
}

# Ensure local data directories exist so Docker bind mounts don't fail.
mkdir -p "${SCRIPT_DIR}/data/logs"
mkdir -p "${SCRIPT_DIR}/data/bitcoin"
mkdir -p "${SCRIPT_DIR}/maxmind_databases"

command="${1:-help}"
shift || true

case "${command}" in
  up)
    services="$(stack_services)"
    # Bash 3 on macOS lacks mapfile; intentional word splitting expands service names.
    # shellcheck disable=SC2086
    compose up -d --build ${services} "$@"
    echo ""
    echo "Stack started. Dashboard: http://localhost:${MAPPER_PORT:-8088}"
    echo "Run './stack.sh logs -f mapper' to tail logs."
    ;;

  down)
    compose down "$@"
    echo "Stack stopped. Data is preserved in ./data/ and ./maxmind_databases/"
    ;;

  upgrade)
    reset_trades="false"
    auto_confirm="false"
    passthrough=()
    for arg in "$@"; do
      case "${arg}" in
        --reset-trades)
          reset_trades="true"
          ;;
        --yes)
          auto_confirm="true"
          ;;
        *)
          passthrough+=("${arg}")
          ;;
      esac
    done
    set -- "${passthrough[@]}"

    # Safe upgrade: rebuild image, replace containers, keep all volumes and bind mounts.
    echo "Upgrading stack (data preserved)..."
    compose pull --ignore-buildable 2>/dev/null || true
    compose build

    if [[ "${reset_trades}" == "true" ]]; then
      echo ""
      echo "Requested: clean trading slate (delete all rows from trades table)."
      if [[ "${auto_confirm}" != "true" ]]; then
        read -r -p "Type RESET_TRADES to continue: " confirm
        if [[ "${confirm}" != "RESET_TRADES" ]]; then
          echo "Aborted trades reset."
          exit 1
        fi
      fi
      compose stop mapper >/dev/null 2>&1 || true
      reset_trades_table
    fi

    services="$(stack_services)"
    # Bash 3 on macOS lacks mapfile; intentional word splitting expands service names.
    # shellcheck disable=SC2086
    compose up -d --force-recreate ${services} "$@"
    echo "Upgrade complete. Dashboard: http://localhost:${MAPPER_PORT:-8088}"
    ;;

  restart)
    compose restart "$@"
    ;;

  fresh)
    echo ""
    echo "WARNING: 'fresh' removes named Docker volumes (Prometheus + Grafana history)."
    echo "SQLite trade history and network data in ./data/ are preserved (host bind mount)."
    echo "Run './stack.sh backup' first to save everything, or press Ctrl-C to abort."
    echo ""
    read -r -p "Type YES to continue: " confirm
    if [[ "${confirm}" != "YES" ]]; then
      echo "Aborted."
      exit 0
    fi
    compose down -v
    compose up -d --build --force-recreate "$@"
    ;;

  backup)
    BACKUP_DIR="${SCRIPT_DIR}/backups/$(date +%Y%m%d-%H%M%S)"
    mkdir -p "${BACKUP_DIR}"
    echo "Backing up to ${BACKUP_DIR}..."

    # SQLite — the most important file.
    if [[ -f "${SCRIPT_DIR}/data/network_map.sqlite3" ]]; then
      cp "${SCRIPT_DIR}/data/network_map.sqlite3" "${BACKUP_DIR}/network_map.sqlite3"
      echo "  OK  network_map.sqlite3 (includes trade history)"
    fi

    # Embedded pruned Bitcoin Core state.
    if [[ -d "${SCRIPT_DIR}/data/bitcoin" ]]; then
      rsync -a "${SCRIPT_DIR}/data/bitcoin/" "${BACKUP_DIR}/bitcoin/"
      echo "  OK  bitcoin/ (embedded pruned node state)"
    fi

    # Logs.
    if [[ -d "${SCRIPT_DIR}/data/logs" ]]; then
      cp -r "${SCRIPT_DIR}/data/logs" "${BACKUP_DIR}/logs"
      echo "  OK  logs/"
    fi

    # MaxMind databases.
    if [[ -d "${SCRIPT_DIR}/maxmind_databases" ]] && ls "${SCRIPT_DIR}/maxmind_databases"/*.mmdb 2>/dev/null | head -1 >/dev/null; then
      cp -r "${SCRIPT_DIR}/maxmind_databases" "${BACKUP_DIR}/maxmind_databases"
      echo "  OK  maxmind_databases/"
    fi

    # .env (if not the example).
    if [[ -f "${SCRIPT_DIR}/.env" ]]; then
      cp "${SCRIPT_DIR}/.env" "${BACKUP_DIR}/.env"
      echo "  OK  .env (API keys and config)"
    fi

    echo ""
    echo "Backup complete: ${BACKUP_DIR}"
    echo "Store this directory somewhere safe before upgrading."
    ;;

  restore)
    RESTORE_PATH="${1:-}"
    if [[ -z "${RESTORE_PATH}" || ! -d "${RESTORE_PATH}" ]]; then
      echo "Usage: ./stack.sh restore <backup-directory>"
      exit 1
    fi
    echo "Restoring from ${RESTORE_PATH}..."
    compose down 2>/dev/null || true
    if [[ -f "${RESTORE_PATH}/network_map.sqlite3" ]]; then
      cp "${RESTORE_PATH}/network_map.sqlite3" "${SCRIPT_DIR}/data/network_map.sqlite3"
      echo "  OK  network_map.sqlite3"
    fi
    if [[ -d "${RESTORE_PATH}/bitcoin" ]]; then
      rsync -a "${RESTORE_PATH}/bitcoin/" "${SCRIPT_DIR}/data/bitcoin/"
      echo "  OK  bitcoin/"
    fi
    if [[ -d "${RESTORE_PATH}/maxmind_databases" ]]; then
      rsync -a "${RESTORE_PATH}/maxmind_databases/" "${SCRIPT_DIR}/maxmind_databases/"
      echo "  OK  maxmind_databases/"
    fi
    echo "Restore complete. Run './stack.sh up' to start."
    ;;

  collect)
    curl -fsS -X POST "http://localhost:${MAPPER_PORT:-8088}/api/collect"
    printf '\n'
    ;;

  maxmind-refresh)
    load_env_file
    : "${MAXMIND_ACCOUNT_ID:?Set MAXMIND_ACCOUNT_ID before refreshing.}"
    : "${MAXMIND_LICENSE_KEY:?Set MAXMIND_LICENSE_KEY before refreshing.}"
    compose run --rm \
      -e MAXMIND_ACCOUNT_ID="${MAXMIND_ACCOUNT_ID}" \
      -e MAXMIND_LICENSE_KEY="${MAXMIND_LICENSE_KEY}" \
      mapper \
      python /app/maxmind/download_maxmind_files.py \
      --account-id "${MAXMIND_ACCOUNT_ID}" \
      --license-key "${MAXMIND_LICENSE_KEY}" \
      --dir /maxmind_databases
    ;;

  ps)
    compose ps "$@"
    ;;

  logs)
    compose logs "$@"
    ;;

  help|-h|--help)
    usage
    ;;

  *)
    compose "${command}" "$@"
    ;;
esac
