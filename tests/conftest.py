import copy
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ai_media_buyer.campaign_management import accounts  # noqa: E402
from ai_media_buyer.storage import db  # noqa: E402
from ai_media_buyer.validation.schema import load_rules  # noqa: E402

# Saturday 2026-12-12 00:00 Asia/Manila == Friday 16:00 UTC
NOW = datetime(2026, 12, 11, 16, 0, tzinfo=timezone.utc)

BASE_CFG = json.loads((ROOT / "config/account.example.json").read_text())
BASE_CFG.update({"account_id": "1234567890", "display_name": "Synthetic Meta Store"})
BASE_CFG["creative_source"] = {"drive_folder_id": "FOLDERAAAA0000000001", "allowed_subfolder_ids": []}
BASE_CFG["structure"] = {"testing_campaign_ids": ["900"], "scaling_campaign_ids": ["800"],
                         "protected_entity_ids": ["700"], "allow_create_cbo": False}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("AMB_HOME", str(tmp_path / "amb"))
    return tmp_path / "amb"


@pytest.fixture
def conn(home):
    c = db.connect()
    yield c
    c.close()


@pytest.fixture
def rules():
    return load_rules()


@pytest.fixture
def cfg():
    return copy.deepcopy(BASE_CFG)


@pytest.fixture
def acct(conn, cfg):
    return accounts.add_account(conn, cfg)


def ts(dt):
    return dt.isoformat()


def days_back(n_days, end=NOW, per_day=None):
    """Daily rows for the last n completed local days before NOW (Manila)."""
    last = date(2026, 12, 11)  # last completed day in Manila when NOW is Sat 00:00
    rows = []
    for i in range(n_days):
        d = last - timedelta(days=n_days - 1 - i)
        r = {"date": d.isoformat(), "spend": 0.0, "impressions": 1000, "clicks": 20, "results": 0, "revenue": 0.0}
        if per_day:
            r.update(per_day(i) if callable(per_day) else per_day)
        rows.append(r)
    return rows


def make_ad(ad_id="1001", created_days_ago=20, edited_days_ago=None, parent_reset_days_ago=None,
            daily=None, campaign_id="900", ad_set_id="9001", budget_type="ABO", status="ACTIVE", assets=None,
            first_delivery_days_ago=None):
    created = NOW - timedelta(days=created_days_ago)
    t = {"created_time": ts(created),
         "first_delivery_time": ts(NOW - timedelta(days=first_delivery_days_ago if first_delivery_days_ago is not None else created_days_ago))}
    if edited_days_ago is not None:
        t["last_significant_edit_time"] = ts(NOW - timedelta(days=edited_days_ago))
    if parent_reset_days_ago is not None:
        t["parent_learning_reset_time"] = ts(NOW - timedelta(days=parent_reset_days_ago))
    return {"ad_id": ad_id, "ad_set_id": ad_set_id, "campaign_id": campaign_id, "campaign_budget_type": budget_type,
            "status": status, "effective_status": status, "timestamps": t,
            "creative_platform_asset_ids": assets or [f"asset-{ad_id}"],
            "daily": daily if daily is not None else []}


def winner_daily(n=10, spend=400.0, results=2, revenue=2000.0):
    # CPA 200 vs target 500, ROAS 5 vs target 2.5
    return days_back(n, per_day={"spend": spend, "results": results, "revenue": revenue})


def snapshot(key, ads, **extra):
    s = {"account_key": key, "captured_at": NOW.isoformat(), "account_total_daily_budget": 5000,
         "tracking_healthy": True, "ads": ads, "campaigns": [], "campaign_daily": {}, "account_daily": []}
    s.update(extra)
    return s


def call_input(action):
    """The exact tool input Claude would send for an action (what `amb action call` prints)."""
    m = json.loads(action["match_json"])
    m.pop("__strict__", None)
    return m


def seed_verdict(conn, key, ad_id, classification="CONFIRMED_LOSER", pause_allowed=True):
    conn.execute("INSERT OR REPLACE INTO ad_state(account_key,ad_id,classification,last_verdict_json,updated_at) "
                 "VALUES (?,?,?,?,?)", (key, ad_id, classification,
                                        json.dumps({"classification": classification, "pause_allowed": pause_allowed}),
                                        NOW.isoformat()))


def seed_snapshot(conn, key, campaigns, total=5000):
    s = {"account_key": key, "campaigns": campaigns, "account_total_daily_budget": total}
    conn.execute("INSERT INTO performance_snapshots(account_key,run_id,captured_at,sha256,snapshot_json) VALUES (?,?,?,?,?)",
                 (key, "seed", NOW.isoformat(), "x", json.dumps(s)))
