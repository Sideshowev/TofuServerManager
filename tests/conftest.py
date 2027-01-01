"""Shared test setup."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture(autouse=True)
def _no_steam_size_lookup(monkeypatch):
    """Before a first install Tofu asks Steam how big the game is when the drive is short
    of room. Tests use a fake SteamCMD, so that lookup stays off unless a test turns it on."""
    import server_manager
    monkeypatch.setattr(server_manager.ServerManager, "ROOM_SURELY_ENOUGH", 0)
