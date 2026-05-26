# Upgrading, Persistence & Data Safety

This document explains exactly what data survives container rebuilds, how to upgrade
without data loss, and how to back up and restore.

---

## What data is stored and where

| Data | Location on host | Survives `./stack.sh upgrade`? | Survives `./stack.sh fresh`? |
|---|---|---|---|
| **SQLite database** (network map + **trade history**) | `./data/network_map.sqlite3` | YES | YES |
| **Application logs** | `./data/logs/mapper.log*` | YES | YES |
| **MaxMind GeoIP databases** | `./maxmind_databases/` | YES | YES |
| **Your `.env` config** | `./.env` | YES | YES |
| Prometheus time-series | Docker named volume `prometheus_data` | YES | **NO** |
| Grafana state / dashboards | Docker named volume `grafana_data` | YES | **NO** |

### The important files are all host bind mounts

`./data/` and `./maxmind_databases/` are mounted from your Mac/Linux filesystem
directly into the container at `/data` and `/maxmind_databases`.  Rebuilding the
Docker image (`--build`) never touches these directories.  Only `./stack.sh fresh`
(which runs `docker compose down -v`) removes the named volumes for Prometheus and
Grafana — and it asks you to confirm before doing so.

**Your trade history and all network observations are safe across every normal
upgrade.**

---

## Safe upgrade workflow

```sh
# 1. Back up first (always good practice)
./stack.sh backup

# 2. Pull the latest code (if tracking a git repo)
git pull

# 3. Rebuild and restart — no data lost
./stack.sh upgrade

# Optional: rebuild + reset only the trading ledger (keeps network snapshots)
./stack.sh upgrade --reset-trades --yes
```

`upgrade` is equivalent to:

```sh
docker compose build           # rebuild the mapper image with new code
docker compose up -d --force-recreate   # replace running containers, keep volumes
```

The SQLite database schema is forward-migrated automatically on startup via
`ALTER TABLE ... ADD COLUMN IF NOT EXISTS` in `store.py`.  You do not need to
manually migrate the database when adding new columns.

---

## Backup and restore

### Back up everything

```sh
./stack.sh backup
# Creates: ./backups/YYYYMMDD-HHMMSS/
#   network_map.sqlite3   — all network observations + trade history
#   logs/                 — application log files
#   maxmind_databases/    — GeoIP databases (large; skip if recently downloaded)
#   .env                  — your API keys and configuration
```

Store the backup directory somewhere safe (another disk, cloud storage) before
any major upgrade or server migration.

### Restore from backup

```sh
./stack.sh down
./stack.sh restore ./backups/20260420-143000
./stack.sh up
```

Restore copies the SQLite database and MaxMind databases back to their host paths
then exits.  The stack is not started automatically — review the restored state
before starting.

---

## Moving to a new machine

1. Run `./stack.sh backup` on the old machine.
2. Copy the entire project folder to the new machine (or copy just the backup).
3. On the new machine:
   ```sh
   cd bitcoin_network_mapper
   cp .env.example .env          # or copy your backed-up .env
   # restore backup if you have one:
   ./stack.sh restore ./backups/YYYYMMDD-HHMMSS
   ./stack.sh up
   ```

The stack will start with all historical data intact.  The ML model will resume
training immediately from the existing snapshot history.

---

## What each command does to data

| Command | Image rebuilt? | Containers replaced? | Named volumes | Bind mounts |
|---|---|---|---|---|
| `./stack.sh up` | Yes (`--build`) | Only if changed | Untouched | Untouched |
| `./stack.sh upgrade` | Yes | Yes (force) | Untouched | Untouched |
| `./stack.sh restart` | No | Restarted | Untouched | Untouched |
| `./stack.sh down` | No | Stopped+removed | Untouched | Untouched |
| `./stack.sh fresh` | Yes | Yes (force) | **DELETED** | Untouched |

---

## Coinbase API key safety

Your Coinbase API key secret (EC private key) is stored in `.env` and never
baked into the Docker image.  It is passed at runtime as an environment variable.

`.env` is listed in `.gitignore` (if you track this project in git — add it
yourself if not).  The backup command copies `.env` so you have it off-machine,
but store it securely (password manager, encrypted storage).

The stack runs in `PAPER_TRADE=true` mode by default.  No real orders are placed
until you explicitly set `PAPER_TRADE=false` in `.env` and restart.

---

## Disk usage estimates

| Item | Typical size after 30 days |
|---|---|
| `network_map.sqlite3` | 50–200 MB depending on peer volume |
| `data/logs/` | 5–20 MB (rotating, 5 × 10 MB files) |
| `maxmind_databases/` | ~70 MB (City + ASN + Country) |
| `prometheus_data` volume | 100–500 MB |
| `grafana_data` volume | 10–50 MB |

SQLite grows linearly with the number of collection cycles and nodes per cycle.
At the default 10-minute interval with 32 peers per cycle it is approximately
100 KB per day of raw observations.
