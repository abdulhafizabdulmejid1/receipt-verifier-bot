from __future__ import annotations

import main
from db.session import Database
from services.config import Settings


def test_build_dispatcher_startup_smoke():
    """Guard against startup crashes (e.g. connector __init__ kwarg mismatches)."""
    db = Database("sqlite:///:memory:")
    db.init()
    try:
        dp = main.build_dispatcher(db=db, settings=Settings())
        reg = dp.workflow_data["registry"]
        assert set(reg.ids()) == {
            "telebirr",
            "cbe",
            "awash",
            "boa",
            "dashen",
            "mpesa",
            "amhara",
            "bunna",
            "zemen",
            "wegagen",
            "abay",
            "siinqee",
            "zamzam",
            "cbebirr",
            "nib",
            "ahadu",
            "coopay",
            "kaafi",
            "ebirr",
        }
        assert [r.name for r in dp.sub_routers] == ["start", "admin", "history", "settings", "verify"]
    finally:
        db.dispose()
