import pytest


@pytest.fixture(autouse=True)
def _betclic_off_by_default(monkeypatch):
    """Les tests plus anciens simulent le réseau d'Unibet et de Winamax seulement : Betclic n'y est pas lu.
    Les tests de Betclic le rallument (DIRECT_BETCLIC=1)."""
    monkeypatch.setenv("DIRECT_BETCLIC", "0")
