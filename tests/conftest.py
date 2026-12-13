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


# Platform lineage of the synthetic entities used throughout the tests.  v2's
# guard resolves every existing entity against the latest platform snapshot
# (never against caller-supplied params), so the fixture account starts with
# a snapshot describing them.
BASE_ADS = [{"ad_id": a, "ad_set_id": s, "campaign_id": c, "status": "ACTIVE"} for a, s, c in [
    ("1001", "9001", "900"), ("2001", "9001", "900"), ("2002", "9001", "900"), ("2999", "9001", "900"),
    ("3001", "9002", "900"), ("3002", "9002", "900"), ("7001", "7100", "700")]]
BASE_AD_SETS = [{"ad_set_id": s, "campaign_id": c, "status": "ACTIVE", "daily_budget": b} for s, c, b in [
    ("9001", "900", 100), ("9002", "900", 100), ("8001", "800", None), ("8100", "800", None), ("7100", "700", 100)]]
BASE_CAMPAIGNS = [{"campaign_id": "900", "budget_type": "ABO", "status": "ACTIVE"},
                  {"campaign_id": "800", "budget_type": "CBO", "status": "ACTIVE", "daily_budget": 1000},
                  {"campaign_id": "700", "budget_type": "ABO", "status": "ACTIVE"}]


def _with_lineage(s: dict, include_ads: bool = True) -> dict:
    s = dict(s)
    ads = list(s.get("ads") or [])
    have = {str(a.get("ad_id")) for a in ads}
    if include_ads:
        ads += [dict(a) for a in BASE_ADS if a["ad_id"] not in have]
    sets = list(s.get("ad_sets") or [])
    have = {str(x.get("ad_set_id")) for x in sets}
    sets += [dict(x) for x in BASE_AD_SETS if x["ad_set_id"] not in have]
    base_c = {x["campaign_id"]: x for x in BASE_CAMPAIGNS}
    camps = [dict(base_c.get(str(x.get("campaign_id")), {}), **x) for x in (s.get("campaigns") or [])]
    have = {str(x.get("campaign_id")) for x in camps}
    camps += [dict(x) for x in BASE_CAMPAIGNS if x["campaign_id"] not in have]
    s.update({"ads": ads, "ad_sets": sets, "campaigns": camps})
    return s


@pytest.fixture
def acct(conn, cfg):
    key = accounts.add_account(conn, cfg)
    s = _with_lineage({"account_key": key, "account_total_daily_budget": 5000})
    conn.execute("INSERT INTO performance_snapshots(account_key,run_id,captured_at,sha256,snapshot_json) VALUES (?,?,?,?,?)",
                 (key, "lineage", NOW.isoformat(), "x", json.dumps(s)))
    verify_caps(conn, key)
    return key


def verify_caps(conn, key, autonomous=True):
    """Simulate a completed verify-connectors run (synthetic schemas) and,
    optionally, the one-time autonomy grant's capability promotion."""
    from ai_media_buyer.adapters import capabilities, runtime_caps
    platform, account_id = key.split(":", 1)
    tools = {}
    for op, tool in capabilities.CAPABILITIES[platform].items():
        if tool:
            tools[tool] = None
    runtime_caps.ingest_tool_list(conn, platform, account_id, tools)
    if autonomous:
        runtime_caps.mark_autonomous(conn, runtime_caps.scope_for(platform, account_id),
                                     [op.split("__")[0] for op in capabilities.CAPABILITIES[platform]] +
                                     list(capabilities.CAPABILITIES[platform]))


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
    # real normalized snapshots carry ad-set/campaign lineage; ads stay exactly as given
    return _with_lineage(s, include_ads=False)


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
    s = _with_lineage({"account_key": key, "campaigns": campaigns, "account_total_daily_budget": total})
    conn.execute("INSERT INTO performance_snapshots(account_key,run_id,captured_at,sha256,snapshot_json) VALUES (?,?,?,?,?)",
                 (key, "seed", NOW.isoformat(), "x", json.dumps(s)))


def refresh_snapshot(conn, key, when=None):
    """A freshly captured platform snapshot (what a run does before dispatch)."""
    when = when or datetime.now(timezone.utc)
    s = _with_lineage({"account_key": key, "account_total_daily_budget": 5000})
    conn.execute("INSERT INTO performance_snapshots(account_key,run_id,captured_at,sha256,snapshot_json) VALUES (?,?,?,?,?)",
                 (key, "refresh", when.isoformat(), "x", json.dumps(s)))
    conn.commit()
