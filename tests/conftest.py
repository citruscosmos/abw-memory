import pytest


@pytest.fixture(autouse=True)
def _no_real_models(monkeypatch):
    """Tests never download models: vector search runs only with a stand-in embedder."""
    monkeypatch.setenv("AMEM_VECTOR", "off")
