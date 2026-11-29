"""Version, updates and the change log, as on GET.ekyc and GET.ocr.

On the Mac mini the console runs from a git checkout of get.route
(console/deploy/mac): Check fetches the branch's upstream and lists what's
waiting; Update fast-forwards only (never over local changes), reinstalls
console/requirements.txt when it changed, proves the new code loads in a
separate process, rolls back if it doesn't, then restarts this server in
place (a few seconds; GET.ride's second Waze server answers meanwhile).

In Docker (the NAS) there is no checkout: the image records which console
commit it was built from (VERSION.json, written at build time), the page lists
the console's newer commits on GitHub, and the update is the rebuild command.

Only changes under console/ are listed: the same repository also holds the
Waze servers (GET.route/), which an update here does not restart.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent  # console/
VERSION_FILE = APP_DIR / "VERSION.json"  # written by the Docker build
REPO = "getgroupmy/get.route"
NAS_UPDATE = ("cd /volume1/docker/get-route-console && sudo docker compose build --no-cache "
              "&& sudo docker compose up -d")
_lock = threading.Lock()
_gh_cache: dict[str, tuple[float, object]] = {}


class UpdateError(RuntimeError):
    pass


def _git(*args: str, timeout: int = 120) -> str:
    r = subprocess.run(["git", "-C", str(APP_DIR), *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise UpdateError(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()[:500]}")
    return r.stdout.strip()


def _is_checkout() -> bool:
    try:
        return _git("rev-parse", "--is-inside-work-tree") == "true"
    except Exception:  # noqa: BLE001 - no git, or not a checkout
        return False


def version() -> dict:
    if _is_checkout():
        return {"commit": _git("rev-parse", "--short", "HEAD"), "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
                "date": _git("log", "-1", "--format=%cI"), "subject": _git("log", "-1", "--format=%s"),
                "where": "git checkout", "can_update": True}
    baked = _baked()
    return {**baked, "branch": "main", "where": "Docker image", "can_update": False, "update_command": NAS_UPDATE}


def _baked() -> dict:
    try:
        d = json.loads(VERSION_FILE.read_text(encoding="utf-8"))
        return {"commit": (d.get("commit") or "")[:7] or None, "date": d.get("date"), "subject": d.get("subject")}
    except Exception:  # noqa: BLE001
        return {"commit": None, "date": None, "subject": None}


# --- what's waiting ------------------------------------------------------------------------------
def check() -> dict:
    v = version()
    if v["where"] == "Docker image":
        return _check_github(v)
    try:
        upstream = _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    except UpdateError:
        return {**v, "updatable": False, "reason": "this branch has no upstream to update from", "waiting": []}
    _git("fetch", "--quiet", timeout=180)
    behind_all = int(_git("rev-list", "--count", f"HEAD..{upstream}") or 0)
    waiting = commits("HEAD", upstream)
    dirty = bool(_git("status", "--porcelain", "--untracked-files=no"))
    reason = None
    if dirty and behind_all:
        reason = "local changes in the checkout: update from the terminal"
    elif behind_all and not waiting:
        reason = "only changes outside the console are waiting (the Waze servers' code); nothing to update here"
    return {**v, "upstream": upstream, "updatable": bool(waiting) and not dirty, "reason": reason,
            "waiting": waiting, "other_changes": behind_all - len(waiting)}


def _check_github(v: dict) -> dict:
    """The console's commits on GitHub main newer than the one this image was built from."""
    rows = _github_commits()
    if rows is None:
        return {**v, "updatable": False, "waiting": [], "reason": "GitHub could not be reached to check"}
    if v.get("commit"):
        cut = next((i for i, r in enumerate(rows) if r["commit"].startswith(v["commit"])), None)
        waiting = rows[:cut] if cut is not None else [r for r in rows if (r["date"] or "") > (v.get("date") or "")]
    else:
        waiting = []
    reason = (f"{len(waiting)} change(s) waiting: rebuild on the NAS" if waiting else None) if v.get("commit") \
        else "this image doesn't say which version it is: rebuild it on the NAS to find out"
    return {**v, "updatable": False, "waiting": waiting, "reason": reason, "rebuild": bool(waiting)}


def _github_commits() -> list[dict] | None:
    hit = _gh_cache.get("console")
    if hit and time.monotonic() - hit[0] < 300:
        return hit[1]  # type: ignore[return-value]
    import httpx
    try:
        r = httpx.get(f"https://api.github.com/repos/{REPO}/commits", params={"path": "console", "sha": "main",
                      "per_page": 50}, headers={"accept": "application/vnd.github+json"}, timeout=10)
        r.raise_for_status()
        rows = [{"commit": c["sha"][:7], "subject": c["commit"]["message"].split("\n", 1)[0],
                 "date": c["commit"]["committer"]["date"], "details": _clean(c["commit"]["message"].partition("\n")[2])}
                for c in r.json()]
    except Exception:  # noqa: BLE001
        return None
    _gh_cache["console"] = (time.monotonic(), rows)
    return rows


def _clean(body: str) -> str:
    return "\n".join(l for l in body.strip().splitlines()
                     if not l.startswith(("Co-Authored-By:", "Claude-Session:", "Co-authored-by:"))).strip()[:2000]


def commits(old: str | None, new: str = "HEAD", limit: int = 200) -> list[dict]:
    """The console's commits in `new` that `old` lacks, newest first (just `new` when old is None)."""
    span = [f"{old}..{new}"] if old else ["-1", new]
    out = _git("log", f"--max-count={limit}", "--format=%h%x02%s%x02%cI%x02%b%x03", *span, "--", ".")
    rows = []
    for rec in out.split("\x03"):
        parts = rec.strip("\n").split("\x02")
        if len(parts) == 4:
            rows.append({"commit": parts[0], "subject": parts[1], "date": parts[2], "details": _clean(parts[3])})
    return rows


# --- change log: one entry per version this server has run ------------------------------------
def _log_path() -> Path:
    from .config import get_settings
    return get_settings().data_dir / "changelog.jsonl"


def changelog(limit: int = 100) -> list[dict]:
    p = _log_path()
    if not p.exists():
        return []
    rows = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows[::-1][:limit]


def record(entry: dict) -> dict:
    entry = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry}
    p = _log_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def _last_version() -> str | None:
    for e in changelog(limit=1000):
        if e.get("status", "updated") == "updated" and e.get("to"):
            return e["to"]
    return None


def note_startup() -> dict | None:
    """Record the running version when it differs from the last one logged, so an
    update made outside the console (git pull, a NAS rebuild) is captured too."""
    v = version()
    if not v.get("commit"):
        return None
    last = _last_version()
    if last and v["commit"].startswith(last[:7]):
        return None
    how = "first recorded version" if not last else ("rebuilt on the NAS" if v["where"] == "Docker image"
                                                       else "updated outside the console")
    changes: list[dict] = []
    if v["where"] == "git checkout":
        try:
            if last:
                _git("merge-base", "--is-ancestor", last, "HEAD")
            changes = commits(last) if last else commits(None)
        except UpdateError:  # the old commit is gone: log just the current one
            changes = commits(None)
    else:
        rows = _github_commits() or []
        new = next((i for i, r in enumerate(rows) if r["commit"].startswith(v["commit"])), None)
        old = next((i for i, r in enumerate(rows) if last and r["commit"].startswith(last[:7])), None)
        if new is not None:
            changes = rows[new:old] if old is not None else rows[new:new + 1]
    return record({"status": "updated", "how": how, "by": None, "from": last[:7] if last else None,
                   "to": v["commit"], "changes": changes})


# --- update (the Mac's git checkout) -----------------------------------------------------------
def _run(cmd: list[str], timeout: int = 900) -> str:
    r = subprocess.run(cmd, cwd=APP_DIR, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise UpdateError(f"{' '.join(cmd[:3])}…: {(r.stderr or r.stdout).strip()[-800:]}")
    return r.stdout


def update() -> dict:
    """Pull, install, verify; raises UpdateError (after rolling back) on failure."""
    if not _lock.acquire(blocking=False):
        raise UpdateError("an update is already running")
    try:
        info = check()
        if not info.get("can_update"):
            raise UpdateError(f"this console runs in Docker: on the NAS, run {NAS_UPDATE}")
        if not info.get("updatable"):
            raise UpdateError(info.get("reason") or "already up to date")
        before = _git("rev-parse", "HEAD")
        req = APP_DIR / "requirements.txt"
        req_before = req.read_bytes()
        steps = []
        _git("merge", "--ff-only", info["upstream"])
        after = _git("rev-parse", "--short", "HEAD")
        steps.append(f"code {before[:7]} → {after}")
        try:
            if req.read_bytes() != req_before:
                _run([sys.executable, "-m", "pip", "install", "-q", "-r", "requirements.txt"])
                steps.append("requirements installed")
            _run([sys.executable, "-c", "import app.main"], timeout=120)  # the new code loads
            steps.append("new version loads")
        except Exception as exc:
            _git("reset", "--hard", before)
            raise UpdateError(f"rolled back to {before[:7]}: {exc}") from exc
        if info.get("other_changes"):
            steps.append(f"{info['other_changes']} change(s) to the Waze servers came in too; they take effect "
                         "when those servers restart")
        return {"steps": steps, "from": before[:7], "to": after, "applied": info["waiting"]}
    finally:
        _lock.release()


def restart_soon(delay: float = 1.0) -> None:
    """Replace this process with a fresh one, same command line, after the response has gone out."""
    def go():
        time.sleep(delay)
        os.execv(sys.executable, [sys.executable, *sys.argv])
    threading.Thread(target=go, daemon=True).start()
