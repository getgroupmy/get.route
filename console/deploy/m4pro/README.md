# waze2.getcdn.link on the Mac Mini M4 Pro

The second GET.route console (`waze2.getcdn.link`, GET.ride's second Waze
server) and a Waze pool run on the office's **Mac Mini M4 Pro**. They moved
there from the NAS in December 2026, and were set up by hand rather than from
this repository's guides, so this page records how they run.

```
 GET.ride ─► waze.getcdn.link  (console, Mac Mini M6)     ──┬─► Mac Mini M6 pool  (GET.route/deploy/mac)
          └► waze2.getcdn.link (console, Mac Mini M4 Pro) ──┴─► M4 Pro pool       (this Mac, port 8100)
```

Each console asks only the two Macs' pools, in the order set on its
**Servers** tab, normally its own Mac's pool first. The NAS pool
(`GET.route/deploy/nas`) is no longer one of their servers.

## What runs, and where

All three are system launch jobs (`/Library/LaunchDaemons`) running as the
user `kabeer`, so they start at boot without anyone logging in.

| Job | What it is | Folder | Listens on |
|---|---|---|---|
| `my.getride.get-route-console` | The console (`waze2.getcdn.link`): `uvicorn app.main:app` | `~/srv/get-route-console/repo/console`, Python in `~/srv/get-route-console/venv` | `127.0.0.1:8088`, this Mac only; its Cloudflare Tunnel brings `waze2.getcdn.link` to it |
| `my.getride.get-route` | The Waze pool: `pool_server.py` and its workers | `~/srv/get-route/repo/GET.route`, Python in `~/srv/get-route/venv` | `*:8100`, the office network (with its `ROUTE_API_KEY`) |
| `my.getride.gmap-console` | The Google Maps console (getgroupmy/get.route.backup) | its own folder | |

Each `repo` folder is a git checkout of getgroupmy/get.route. The console's
settings (`WZ_ADMIN_TOKEN`, `WZ_SECRET_KEY`, `WZ_DATA_DIR`) come from its job
or a `.env` beside it; its database is in `WZ_DATA_DIR`.

The Mac also has GitHub Actions runners registered for get.route,
get.route.apple and get.route.backup (`actions.runner.getgroupmy-*`). No
workflow in this repository uses the get.route one yet, so nothing here is
updated by GitHub on its own.

## Check it

```bash
curl -s https://waze2.getcdn.link/health; echo
```

`{"status":"ok","service":"get.route","role":"console","servers":2,"servers_online":2}`.
On the Mac:

```bash
sudo launchctl list | grep my.getride; curl -s http://127.0.0.1:8088/health; echo; curl -s http://127.0.0.1:8100/health; echo
```

Each job shows a process number; a `-` means it isn't running (the number
after it is how it last stopped).

## Update it

**The console:** in it (`waze2.getcdn.link/admin`), **Changelog › Check for
updates**, then **Update and restart** (owners and admins). Its folder is a
git checkout, so the console brings in the latest `main` itself, checks the
new version starts, and restarts. From the terminal instead:

```bash
cd ~/srv/get-route-console/repo && git pull && ~/srv/get-route-console/venv/bin/pip install -q -r console/requirements.txt && sudo launchctl kickstart -k system/my.getride.get-route-console
```

**The Waze pool** (closes its Chrome windows; the first calls after it are
slower, and the console asks the Mac Mini M6's pool meanwhile):

```bash
cd ~/srv/get-route/repo && git pull && ~/srv/get-route/venv/bin/pip install -q -r GET.route/requirements.txt && sudo launchctl kickstart -k system/my.getride.get-route
```

## Back it up

Time Machine (or the NAS's Time Machine share) covers `~/srv`; check that it
also covers the console's `WZ_DATA_DIR` and settings if they're elsewhere.
Without `WZ_SECRET_KEY` the servers' keys in the database can't be read.
