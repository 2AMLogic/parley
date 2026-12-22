import socket

import pytest

from tests.integrations.prolific.support import make_client


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("A test tried to open a network connection")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


@pytest.fixture
def studies():
    return make_client("studies")


@pytest.fixture
def submissions():
    return make_client("submissions")


@pytest.fixture
def bonuses():
    return make_client("bonuses")


@pytest.fixture
def errors():
    return make_client("errors")


@pytest.fixture
def filters():
    return make_client("filters")
