"""Verrou du site : rien de lisible ne doit être publié, et la base ne doit jamais se perdre."""
import json
import sqlite3

import pytest
from cryptography.exceptions import InvalidTag

from valuebet import coffre, loop, push

PW = "ballon corner sifflet café"


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setenv("SITE_PASSWORD", PW)
    monkeypatch.setenv("PULSESCORE_KEY", "ps-secret-123456789")
    monkeypatch.setenv("ODDS_API_KEY", "oa-secret-987654321")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    return monkeypatch


def _live(out):
    out.mkdir()
    (out / "data.json").write_text(json.dumps({"play": ["PARI-TRÈS-SECRET"]}, ensure_ascii=False))
    con = sqlite3.connect(out / "state.db")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE t (x TEXT)")
    con.execute("INSERT INTO t VALUES ('APPRENTISSAGE')")
    con.commit()
    con.close()


def test_published_files_reveal_nothing(tmp_path, keys):
    out, site = tmp_path / "live", tmp_path / "site"
    _live(out)
    site.mkdir()
    loop.prepare(out, site)
    names = {p.name for p in site.iterdir()}
    assert {"index.html", "sw.js", "data.enc", "state.enc"} <= names
    assert not any(n.startswith(("data.json", "state.db", "state.copie")) for n in names)
    for p in site.iterdir():
        b = p.read_bytes()
        assert "PARI-TRÈS-SECRET".encode() not in b and b"APPRENTISSAGE" not in b and PW.encode() not in b and b"ps-secret" not in b
    box = (site / "data.enc").read_bytes()
    assert json.loads(coffre.open_data(box, PW))["play"] == ["PARI-TRÈS-SECRET"]
    with pytest.raises(InvalidTag):
        coffre.open_data(box, PW + "x")


def test_state_survives_restart_and_key_changes(tmp_path, keys):
    out, site, new = tmp_path / "live", tmp_path / "site", tmp_path / "new"
    _live(out)
    site.mkdir(), new.mkdir()
    loop.prepare(out, site)
    box = (site / "state.enc").read_bytes()
    (new / "state.enc").write_bytes(box)
    for name, value in (("SITE_PASSWORD", "un autre mot de passe"), ("PULSESCORE_KEY", "nouvelle clé")):
        keys.setenv(name, value)
        coffre.restore(new)
        assert sqlite3.connect(new / "state.db").execute("SELECT x FROM t").fetchone() == ("APPRENTISSAGE",)
    keys.setenv("ODDS_API_KEY", "nouvelle clé aussi")       # les deux perdues : on refuse, on n'écrase pas
    with pytest.raises(coffre.Illisible):
        coffre.restore(new)


def test_unreadable_state_stops_the_job(tmp_path, keys):
    out = tmp_path / "live"
    out.mkdir()
    (out / "state.enc").write_bytes(b"VBS1" + b"0" * 300)
    flag = tmp_path / "sortie"
    keys.setenv("GITHUB_OUTPUT", str(flag))
    keys.setattr("sys.argv", ["loop", "--out", str(out)])
    with pytest.raises(SystemExit):
        loop.main()
    assert "stop=1" in flag.read_text() and not (out / "state.db").exists()


def test_never_public_again_by_accident(tmp_path, keys):
    out, site, again = tmp_path / "live", tmp_path / "site", tmp_path / "again"
    _live(out)
    site.mkdir(), again.mkdir()
    loop.prepare(out, site)
    before = (out / "data.enc").read_bytes()
    keys.delenv("SITE_PASSWORD")
    (out / "data.json").write_text('{"play": ["NOUVEAU"]}')
    loop.prepare(out, again)
    assert not (again / "data.json").exists() and not (again / "state.db").exists()
    assert (again / "data.enc").read_bytes() == before


def test_without_password_nothing_changes(tmp_path, keys):
    keys.delenv("SITE_PASSWORD")
    out, site = tmp_path / "live", tmp_path / "site"
    _live(out)
    site.mkdir()
    loop.prepare(out, site)
    names = {p.name for p in site.iterdir()}
    assert {"data.json", "state.db", "index.html"} <= names and "data.enc" not in names


def test_relay_channel_is_secret_once_locked(keys):
    locked = push.topic("CLE")
    keys.delenv("SITE_PASSWORD")
    assert push.topic("CLE") != locked
