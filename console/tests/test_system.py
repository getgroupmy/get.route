"""Changelog and update (as on GET.ekyc and GET.ocr)."""
import json

from app import system
from tests.conftest import ADMIN


def test_the_changelog_records_the_running_version_once(env, monkeypatch, tmp_path):
    c, _ = env
    monkeypatch.setattr(system, "_log_path", lambda: tmp_path / "changelog.jsonl")
    monkeypatch.setattr(system, "_is_checkout", lambda: False)
    vf = tmp_path / "VERSION.json"
    vf.write_text(json.dumps({"commit": "abcdef1234", "date": "2026-11-29T01:00:00Z", "subject": "Console: stress test"}))
    monkeypatch.setattr(system, "VERSION_FILE", vf)
    monkeypatch.setattr(system, "_github_commits", lambda: [
        {"commit": "abcdef1", "subject": "Console: stress test", "date": "2026-11-29T01:00:00Z", "details": ""}])
    assert system.note_startup()["how"] == "first recorded version"
    assert system.note_startup() is None  # same version: nothing new
    d = c.get("/admin/api/changelog", headers=ADMIN).json()
    assert d["current"]["commit"] == "abcdef1" and d["current"]["where"] == "Docker image"
    assert [e["to"] for e in d["entries"]] == ["abcdef1"]
    assert d["entries"][0]["changes"][0]["subject"] == "Console: stress test"


def test_docker_shows_what_is_waiting_and_the_rebuild_command(env, monkeypatch, tmp_path):
    c, _ = env
    monkeypatch.setattr(system, "_log_path", lambda: tmp_path / "changelog.jsonl")
    monkeypatch.setattr(system, "_is_checkout", lambda: False)
    vf = tmp_path / "VERSION.json"
    vf.write_text(json.dumps({"commit": "1111111aaa", "date": "2026-11-28T01:00:00Z", "subject": "old"}))
    monkeypatch.setattr(system, "VERSION_FILE", vf)
    monkeypatch.setattr(system, "_github_commits", lambda: [
        {"commit": "2222222", "subject": "Console: changelog", "date": "2026-11-29T02:00:00Z", "details": ""},
        {"commit": "1111111", "subject": "old", "date": "2026-11-28T01:00:00Z", "details": ""}])
    s = c.get("/admin/api/system", headers=ADMIN).json()
    assert s["updatable"] is False and s["can_update"] is False and "docker compose build" in s["update_command"]
    assert [w["commit"] for w in s["waiting"]] == ["2222222"]
    r = c.post("/admin/api/system/update", headers=ADMIN)
    assert r.status_code == 409 and "Docker" in r.json()["detail"]
    entries = c.get("/admin/api/changelog", headers=ADMIN).json()["entries"]
    assert entries[0]["status"] == "failed"


def test_only_owners_and_admins_may_update(env):
    c, _ = env
    r = c.post("/admin/api/admins", json={"username": "dev", "password": "a-long-password-1", "role": "developer"}, headers=ADMIN)
    assert r.status_code in (200, 201), r.text
    login = c.post("/admin/session/login", json={"username": "dev", "password": "a-long-password-1"})
    assert login.status_code == 200, login.text
    assert c.get("/admin/api/system").status_code == 403
    assert c.post("/admin/api/system/update").status_code == 403
    assert c.get("/admin/api/changelog").status_code == 200


def _sh(*cmd, cwd):
    import subprocess
    subprocess.run(cmd, cwd=cwd, check=True, capture_output=True)


def _repo_with_upstream(tmp_path):
    """origin (bare) <- work (pushes changes) ; clone = the Mac's checkout, console/ inside it."""
    origin, work, clone = tmp_path / "origin.git", tmp_path / "work", tmp_path / "clone"
    _sh("git", "init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    _sh("git", "clone", "-q", str(origin), str(work), cwd=tmp_path)
    for k, v in (("user.email", "t@example.com"), ("user.name", "t")):
        _sh("git", "config", k, v, cwd=work)
    (work / "console" / "app").mkdir(parents=True)
    (work / "console" / "app" / "__init__.py").write_text("")
    (work / "console" / "app" / "main.py").write_text("X = 1\n")
    (work / "console" / "requirements.txt").write_text("")
    _sh("git", "add", "-A", cwd=work); _sh("git", "commit", "-qm", "first", cwd=work); _sh("git", "push", "-q", "origin", "main", cwd=work)
    _sh("git", "clone", "-q", str(origin), str(clone), cwd=tmp_path)
    return work, clone


def test_the_mac_checkout_updates_and_rolls_back(monkeypatch, tmp_path):
    work, clone = _repo_with_upstream(tmp_path)
    monkeypatch.setattr(system, "APP_DIR", clone / "console")
    monkeypatch.setattr(system, "_log_path", lambda: tmp_path / "changelog.jsonl")
    assert system.check()["updatable"] is False  # up to date
    (work / "console" / "app" / "main.py").write_text("X = 2\n")
    (work / "GET.route").mkdir(); (work / "GET.route" / "pool.py").write_text("# pool\n")
    _sh("git", "add", "-A", cwd=work); _sh("git", "commit", "-qm", "Console: two", cwd=work); _sh("git", "push", "-q", "origin", "main", cwd=work)
    c = system.check()
    assert c["updatable"] and [w["subject"] for w in c["waiting"]] == ["Console: two"]
    out = system.update()
    assert "new version loads" in out["steps"] and (clone / "console" / "app" / "main.py").read_text() == "X = 2\n"
    # a broken version is rolled back and the running one stays
    (work / "console" / "app" / "main.py").write_text("this is not python\n")
    _sh("git", "add", "-A", cwd=work); _sh("git", "commit", "-qm", "Console: broken", cwd=work); _sh("git", "push", "-q", "origin", "main", cwd=work)
    import pytest
    with pytest.raises(system.UpdateError, match="rolled back"):
        system.update()
    assert (clone / "console" / "app" / "main.py").read_text() == "X = 2\n"
