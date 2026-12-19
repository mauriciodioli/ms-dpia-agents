"""Shared test guards: no test may reach Bot421 over the network."""
import pytest
import requests


@pytest.fixture(autouse=True)
def _no_bot421_network(monkeypatch):
    """Operation 12 checks Bot421's public checkout endpoint; tests mock it explicitly."""
    from agent_engine import business_cart

    def blocked(*args, **kwargs):
        raise requests.ConnectionError('Bot421 network is disabled in tests')

    monkeypatch.setattr(business_cart.requests, 'get', blocked)
    business_cart._cache.clear()
    yield
