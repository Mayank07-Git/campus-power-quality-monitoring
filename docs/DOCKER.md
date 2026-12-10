# Dashboard in Docker

The dashboard (login, roles, status, reports & files, DuckDB ingest every 5 min) runs in one container.
The **collector is not in Docker**: it runs on the Windows lab PC, where Docker is not allowed.

## What the container needs
| Mount | Inside | Mode | What |
|---|---|---|---|
| `SCIEBO_DIR` | `/data/sciebo` | read-only | the synced sciebo folder *Lab Data for power quality* |
| `ANALYSIS_DIR` | `/analysis` | read-only | the analysis package (`ingest/`, `en50160/`) |
| `./state` | `/state` | read-write | `its.duckdb`, `mirror/` (copies of the day files), `users.json` |

Disk: the mirror and DuckDB grow by roughly 0.5–1 GB per day of data.

## First start (WSL or Linux with Docker)
```bash
cd ~/campus-power-quality-monitoring
cp .env.example .env            # then edit the two folders in .env
mkdir -p state
docker compose build
# first account (asks for the password; min. 10 characters)
docker compose run --rm dashboard python dashboard/users.py --file /state/users.json add mayank --role admin --name "Mayank"
docker compose up -d
docker compose logs -f          # first load of all day files takes a few minutes
```
Open http://127.0.0.1:8050 and sign in.

## Everyday
```bash
docker compose ps                         # running?
docker compose logs --tail 50             # what did it load?
docker compose restart                    # after adding users or changing roles
docker compose down                       # stop
git pull && docker compose build && docker compose up -d     # new version
```
More accounts: `docker compose run --rm dashboard python dashboard/users.py --file /state/users.json add <name> --role <admin|team|professor|staff|guest>`

## Reaching it from other devices
- The port is bound to `127.0.0.1` on purpose. Other devices come in through **Tailscale** (invite-only) or,
  on a TH Köln server, through an HTTPS reverse proxy (then start with `--secure-cookie`).
- Never publish port 8050 directly to the internet.

## Without Docker
`./dashboard/live.sh` as before. With accounts: add `--users dashboard/users.json` (and `--host 0.0.0.0` only
together with Tailscale or a proxy).
