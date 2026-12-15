"""Comptes : chaque identifiant ouvre les mêmes données, sans qu'aucun mot de passe ni identifiant soit publié."""
import json

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import gzip

from valuebet import coffre, comptes

PW = "ballon corner sifflet café"


def test_extra_account_opens_data_and_reveals_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("SITE_PASSWORD", PW)
    monkeypatch.setenv("PULSESCORE_KEY", "ps-secret-123456789")
    box = coffre.seal_data(json.dumps({"play": ["SECRET"]}).encode(), PW)
    key = comptes.main_key(PW, box[4:20])
    f = tmp_path / "comptes.json"
    d = comptes.add(comptes.load(f), key, "Principal", None)
    comptes.add(d, key, "Ami-Un", "mot de passe ami")
    comptes.save(d, f)
    raw = f.read_text()
    assert "Ami-Un".lower() not in raw.lower() and "mot de passe ami" not in raw and PW not in raw
    e = comptes.load(f)["comptes"][comptes.ident("  ami-un ")]
    k = comptes.unwrap(e, "mot de passe ami")
    assert json.loads(gzip.decompress(AESGCM(k).decrypt(box[20:32], box[32:], box[:4]))) == {"play": ["SECRET"]}
    with pytest.raises(InvalidTag):
        comptes.unwrap(e, "mauvais")
    assert not comptes.stale(key, f)
    assert comptes.stale(comptes.main_key("autre", box[4:20]), f)
