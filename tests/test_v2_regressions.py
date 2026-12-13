"""V2 regression tests: one test per confirmed issue in the V2 audit brief
(section 30). Synthetic data and mocked connector responses only; no live
advertising calls are made anywhere in this suite."""
import copy
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from conftest import (BASE_CFG, NOW, ROOT, _with_lineage, call_input, days_back, make_ad, refresh_snapshot,
                      seed_snapshot, seed_verdict, snapshot, verify_caps, winner_daily)
from ai_media_buyer.adapters import calls, runtime_caps
from ai_media_buyer.adapters.calls import InvalidActionParams, UnsupportedOperation, build_call
from ai_media_buyer.analytics.metrics import DataQualityError, aggregate
from ai_media_buyer.campaign_management import accounts, actions
from ai_media_buyer.constants import Classification as C
from ai_media_buyer.creative_registry import drive_link, registry
from ai_media_buyer.decision_engine import migration
from ai_media_buyer.decision_engine.classifier import classify
from ai_media_buyer.decision_engine.cycle import run_cycle
from ai_media_buyer.discovery import accounts as dacc
from ai_media_buyer.discovery import campaigns as dcamp
from ai_media_buyer.risk_management import locks
from ai_media_buyer.runtime import autonomy, context as ctxmod, run as runmod
from ai_media_buyer.scheduling import heartbeat, schedule
from ai_media_buyer.storage import db, settings
from ai_media_buyer.util import get_tz

FOLDER = "FOLDERAAAA0000000001"


def _snap_store(conn, key, s, when=NOW):
    conn.execute("INSERT INTO performance_snapshots(account_key,run_id,captured_at,sha256,snapshot_json) VALUES (?,?,?,?,?)",
                 (key, "t", when.isoformat(), "x", json.dumps(s)))
    conn.commit()


def _raw_campaigns():
    return [
        {"id": "900", "name": "ABO | TEST | Serum | PH", "objective": "OUTCOME_SALES", "effective_status": "ACTIVE",
         "ad_sets": [{"id": "9001", "daily_budget": 100, "optimization_goal": "OFFSITE_CONVERSIONS"},
                     {"id": "9002", "daily_budget": 100}]},
        {"id": "800", "name": "CBO | SCALING | Serum | PH", "objective": "OUTCOME_SALES", "effective_status": "ACTIVE",
         "daily_budget": 3000, "spend_7d": 9000, "results_7d": 40, "ad_sets": [{"id": "8001"}]},
        {"id": "700", "name": "Old winners ABO", "objective": "OUTCOME_SALES", "effective_status": "ACTIVE",
         "ad_sets": [{"id": "7100", "daily_budget": 500}], "created_time": "2025-01-01T00:00:00+00:00",
         "spend_7d": 3500, "results_7d": 20},
    ]


# 1
def test_01_campaign_ids_discovered_automatically(conn, cfg):
    cfg = copy.deepcopy(cfg)
    cfg["structure"] = {"testing_campaign_ids": [], "scaling_campaign_ids": [], "protected_entity_ids": []}
    key = accounts.add_account(conn, cfg)
    res = dcamp.discover(conn, key, cfg, _raw_campaigns(), NOW, "meta")
    assert set(res["normalized"]) == {"900", "800", "700"}
    prop = dcamp.proposal(conn, key)
    roles = {r: [c["campaign_id"] for c in prop[r]["choices"]] for r in dcamp.MANAGEABLE}
    assert "900" in roles["ABO_TESTING"] and "800" in roles["CBO_SCALING"]
    dcamp.confirm(conn, key, {"ABO_TESTING": "900", "CBO_SCALING": "800"})
    assert dcamp.managed_role(conn, key, "900") == "ABO_TESTING"
    assert dcamp.managed_role(conn, key, "800") == "CBO_SCALING"
    assert dcamp.managed_role(conn, key, "700") is None  # never auto-enrolled


# 2
def test_02_multiple_matching_campaigns_presented_by_name(conn, cfg):
    cfg = copy.deepcopy(cfg)
    cfg["structure"] = {"testing_campaign_ids": [], "scaling_campaign_ids": [], "protected_entity_ids": []}
    key = accounts.add_account(conn, cfg)
    raw = _raw_campaigns() + [{"id": "801", "name": "CBO | SCALING | Serum | SG", "objective": "OUTCOME_SALES",
                               "effective_status": "ACTIVE", "daily_budget": 2000, "ad_sets": [{"id": "8011"}]}]
    dcamp.discover(conn, key, cfg, raw, NOW, "meta")
    p = dcamp.proposal(conn, key)["CBO_SCALING"]
    assert p["decision"] == "ask_user" and len(p["choices"]) >= 2
    text = dcamp.render_choices(dcamp.proposal(conn, key))
    assert "CBO | SCALING | Serum | SG" in text and "1." in text or "1)" in text
    res = dcamp.confirm(conn, key, {})
    assert "CBO_SCALING" in res["needs_user_choice"]  # nothing guessed


# 3
@pytest.mark.parametrize("link", [
    "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz01234?usp=sharing",
    "https://drive.google.com/drive/u/1/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz01234",
    "https://drive.google.com/open?id=1AbCdEfGhIjKlMnOpQrStUvWxYz01234",
    "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz01234?resourcekey=0-AbC_def",
    "1AbCdEfGhIjKlMnOpQrStUvWxYz01234",
])
def test_03_drive_shareable_urls_resolved(link):
    ref = drive_link.parse_folder_link(link)
    assert ref.folder_id == "1AbCdEfGhIjKlMnOpQrStUvWxYz01234"


# 4
def test_04_resource_keys_handled_securely(conn, cfg):
    ref = drive_link.parse_folder_link("https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz01234"
                                       "?resourcekey=0-SECRETkey")
    assert ref.resource_key == "0-SECRETkey"
    hdr = drive_link.resource_key_header(ref.folder_id, ref.resource_key)
    assert "0-SECRETkey" in json.dumps(hdr)
    # resource keys live only in local state: the example config shipped in the repo carries none
    assert "resourcekey" not in (ROOT / "config/account.example.json").read_text().lower()
    assert "SECRET" not in repr(ref.as_config().get("drive_folder_id"))


# 5
@pytest.mark.parametrize("bad", [
    "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWxYz01234/view",
    "https://evil.example.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz01234",
    "http://drive.google.com.evil.io/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz01234",
    "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz01234/edit",
    "not a link", "",
])
def test_05_invalid_folder_links_rejected(bad):
    with pytest.raises(drive_link.DriveLinkError):
        drive_link.parse_folder_link(bad)
    meta = {"id": "X", "mimeType": "image/png"}
    assert drive_link.verify_folder_metadata(meta, "X")["ok"] is False


def _reg(conn, key, cfg, fid="fileAAAAAAAA01", sha="a" * 64, name="ad.mp4"):
    return registry.register(conn, key, cfg, drive_file_id=fid, drive_folder_id=FOLDER, sha256=sha, file_name=name)


# 6
def test_06_untested_registered_creative_remains_eligible(conn, acct, cfg):
    r1 = _reg(conn, acct, cfg)
    again = _reg(conn, acct, cfg)
    assert again.creative_uid == r1.creative_uid
    assert registry.eligible_for_testing(conn, acct, r1.creative_uid)[0] is True


# 7
def test_07_failed_upload_can_resume(conn, acct, cfg):
    uid = _reg(conn, acct, cfg).creative_uid
    for st in ("DOWNLOADING", "DOWNLOADED", "UPLOADING"):
        registry.transition(conn, acct, uid, st)
    registry.transition(conn, acct, uid, "FAILED_RETRYABLE", error="timeout")
    pend = registry.retry_pending(conn, acct)
    assert pend[0]["creative_uid"] == uid and pend[0]["next_step"] == "reconcile_then_retry"
    registry.transition(conn, acct, uid, "UPLOADING")
    registry.transition(conn, acct, uid, "UPLOADED", platform_asset_id="img-1")
    registry.transition(conn, acct, uid, "DRAFT_CREATED", draft_ad_id="d1")
    assert registry.eligible_for_testing(conn, acct, uid)[0] is False  # draft is resumed, never duplicated
    assert registry.retry_pending(conn, acct)[0]["next_step"] == "publish_existing_draft"


# 8
def test_08_previously_tested_creative_cannot_be_relaunched(conn, acct, cfg):
    uid = _reg(conn, acct, cfg).creative_uid
    for st in ("DOWNLOADING", "DOWNLOADED", "UPLOADING"):
        registry.transition(conn, acct, uid, st)
    registry.transition(conn, acct, uid, "UPLOADED", platform_asset_id="img-1")
    with pytest.raises(registry.LifecycleError):
        registry.transition(conn, acct, uid, "PUBLISHED", publication_verified=True)  # no draft yet
    registry.transition(conn, acct, uid, "DRAFT_CREATED", draft_ad_id="d1")
    registry.transition(conn, acct, uid, "PUBLISHED", publication_verified=True)
    with pytest.raises(registry.LifecycleError):
        registry.transition(conn, acct, uid, "TESTING")  # delivery not yet confirmed
    registry.transition(conn, acct, uid, "TESTING", delivery_confirmed=True)
    assert registry.eligible_for_testing(conn, acct, uid)[0] is False
    renamed = _reg(conn, acct, cfg, fid="fileAAAAAAAA02", name="copy.mp4")  # same bytes, new file id
    assert registry.eligible_for_testing(conn, acct, renamed.creative_uid)[0] is False if renamed.creative_uid != uid else True


# 9
def test_09_renamed_identical_creative_deduplicated(conn, acct, cfg):
    r1 = _reg(conn, acct, cfg, fid="fileAAAAAAAA01", name="hook_v1.mp4")
    r2 = _reg(conn, acct, cfg, fid="fileAAAAAAAA77", name="FINAL final.mp4")
    assert r2.decision in ("DUPLICATE", "KNOWN") and r2.creative_uid == r1.creative_uid and r2.matched_on == "sha256"
    # a genuinely revised file under the SAME Drive id is a revision, not a duplicate
    r3 = _reg(conn, acct, cfg, fid="fileAAAAAAAA01", sha="b" * 64, name="hook_v1.mp4")
    assert r3.decision == "REVISION" and r3.creative_uid != r1.creative_uid


# 10
def test_10_updated_config_cannot_reuse_other_accounts_folder(conn, acct, cfg):
    other = dict(copy.deepcopy(cfg), account_id="5555555555", display_name="Other",
                 creative_source={"drive_folder_id": "FOLDERBBBB0000000002", "allowed_subfolder_ids": []})
    okey = accounts.add_account(conn, other)
    other["creative_source"] = {"drive_folder_id": FOLDER, "allowed_subfolder_ids": []}
    with pytest.raises(accounts.AccountError):
        accounts.update_account(conn, okey, other)
    # nested: the other account's folder is an ancestor of this one
    other["creative_source"] = {"drive_folder_id": "FOLDERCCCC0000000003", "allowed_subfolder_ids": [],
                                "ancestor_folder_ids": [FOLDER]}
    with pytest.raises(accounts.AccountError):
        accounts.update_account(conn, okey, other)


# 11
def test_11_unknown_campaigns_cannot_be_modified(conn, acct, rules):
    settings.set_account_mode(conn, acct, "autonomous")
    s = _with_lineage({"account_key": acct, "account_total_daily_budget": 5000,
                       "ads": [{"ad_id": "6001", "ad_set_id": "6100", "campaign_id": "600"}],
                       "ad_sets": [{"ad_set_id": "6100", "campaign_id": "600", "daily_budget": 50}]})
    _snap_store(conn, acct, s)
    seed_verdict(conn, acct, "6001")
    a = actions.plan(conn, acct, "pause_ad", "6001", {"reason_code": "performance"}, rules, "x", now=NOW)
    assert a["status"] == "blocked" and "not a managed" in a["block_reasons"]
    b = actions.plan(conn, acct, "pause_ad", "99999", {"reason_code": "performance"}, rules, "x", now=NOW)
    assert b["status"] == "blocked"  # not in the platform snapshot at all


# 12
def test_12_unmanaged_abo_cannot_supply_winners(conn, acct, cfg, rules):
    settings.set_account_mode(conn, acct, "autonomous")
    w = make_ad("7001", campaign_id="700", ad_set_id="7100", daily=winner_daily(10))
    w["managed_role"] = None
    v = classify(w, cfg, rules, NOW)
    assert v.promote_allowed is False
    out = run_cycle(conn, acct, snapshot(acct, [w], campaigns=[{"campaign_id": "800", "budget_type": "CBO",
                    "daily_budget": 3000, "destination_ad_set_id": "8001", "destination_active_ads": 1}]), now=NOW)
    assert not [a for a in out["actions"] if a["action_type"] == "duplicate_ad_to_campaign" and a["status"] != "blocked"]
    a = actions.plan(conn, acct, "duplicate_ad_to_campaign", "7001", {"destination_ad_set_id": "8001"}, rules, "y", now=NOW)
    assert a["status"] == "blocked"


# 13
def test_13_missing_purchase_data_cannot_trigger_loser(cfg, rules):
    daily = days_back(10, per_day={"spend": 600, "results": 0, "revenue": 0})
    for d in daily:
        d["metric_states"] = {"results": "MISSING"}
    v = classify(make_ad(daily=daily), cfg, rules, NOW)
    assert v.classification != C.CONFIRMED_LOSER and v.pause_allowed is False
    ad = make_ad(daily=days_back(10, per_day={"spend": 600, "results": 0, "revenue": 0}))
    ad["tracking_healthy"] = False
    v2 = classify(ad, cfg, rules, NOW)
    assert v2.pause_allowed is False


def _b(conn, acct, cfg, rules, copy_daily, camp_daily, acct_daily=None):
    conn.execute("INSERT OR REPLACE INTO migration_registry(account_key,original_ad_id,duplicated_ad_id,destination_ad_set_id,"
                 "duplicated_at,status,updated_at) VALUES (?,?,?,?,?,?,?)",
                 (acct, "3001", "8888", "8001", NOW.isoformat(), "MIGRATION_PENDING", NOW.isoformat()))
    orig = make_ad("3001", daily=winner_daily(10))
    cp = make_ad("8888", campaign_id="800", ad_set_id="8001", budget_type="CBO", created_days_ago=12, daily=copy_daily)
    ad_ = acct_daily or days_back(7, per_day={"spend": 3000, "results": 15, "revenue": 15000})
    return migration.stage_b(conn, acct, cfg, rules, orig, cp, camp_daily, ad_, True, NOW)


GOOD_CAMP = days_back(7, per_day={"spend": 1000, "results": 4, "revenue": 4000})


# 14
def test_14_nonconsecutive_dates_cannot_satisfy_migration(conn, acct, cfg, rules):
    d = winner_daily(10)
    del d[-2]  # a gap inside the 3-day window
    res = _b(conn, acct, cfg, rules, d, GOOD_CAMP)
    assert res["conditions"]["B2_three_consecutive_profitable_days"] == "INSUFFICIENT_DATA"
    assert res["result"] != "PASS" and "missing" in res["conditions"]["_window"]["copy"]
    dup = winner_daily(10) + [dict(winner_daily(10)[-1])]
    assert _b(conn, acct, cfg, rules, dup, GOOD_CAMP)["result"] != "PASS"


# 15
def test_15_incomplete_days_cannot_satisfy_migration(conn, acct, cfg, rules):
    d = winner_daily(10)
    d[-1]["complete"] = False
    res = _b(conn, acct, cfg, rules, d, GOOD_CAMP)
    assert res["result"] != "PASS" and "incomplete" in res["conditions"]["_window"]["copy"]
    # today's (in-progress) local date is never part of the window
    window = migration.required_window(NOW, "Asia/Manila")
    today = NOW.astimezone(get_tz("Asia/Manila")).date().isoformat()
    assert today not in window and len(window) == 3


# 16
def test_16_campaign_profitability_cannot_replace_copy_profitability(conn, acct, cfg, rules):
    weak = days_back(10, per_day={"spend": 400, "results": 0.5, "revenue": 400})
    res = _b(conn, acct, cfg, rules, weak, GOOD_CAMP)
    assert res["conditions"]["B2_three_consecutive_profitable_days"] == "FAIL" and res["result"] == "FAIL"


# 17
def test_17_migration_windows_aligned(conn, acct, cfg, rules):
    shifted_camp = [dict(r, date=(datetime.fromisoformat(r["date"]) - timedelta(days=1)).date().isoformat())
                    for r in days_back(3, per_day={"spend": 1000, "results": 4, "revenue": 4000})]
    res = _b(conn, acct, cfg, rules, winner_daily(10), shifted_camp)
    assert res["conditions"]["B2_three_consecutive_profitable_days"] == "INSUFFICIENT_DATA"
    ok = _b(conn, acct, cfg, rules, winner_daily(10), GOOD_CAMP)
    assert ok["conditions"]["_window"]["dates"] == migration.required_window(NOW, cfg.get("timezone"))


TK_CFG = None


@pytest.fixture
def tk(conn, cfg):
    t = copy.deepcopy(cfg)
    t.update(platform="tiktok", account_id="7000000000001", display_name="Synthetic TikTok",
             creative_source={"drive_folder_id": "FOLDERTTTT0000000009", "allowed_subfolder_ids": []},
             structure={"testing_campaign_ids": ["t900"], "scaling_campaign_ids": ["t800"], "protected_entity_ids": []})
    key = accounts.add_account(conn, t)
    return key, t


# 18
def test_18_standard_tiktok_cannot_use_smart_plus_operations(tk):
    _key, t = tk
    std = build_call("tiktok", t, "pause_ad", "a1", {"family": "standard"})
    assert std["tool"].endswith("tool_execute") and std["match"]["tool_name"] == "ad_status_update"
    sp = build_call("tiktok", t, "pause_ad", "a1", {"family": "smart_plus"})
    assert "smart_plus" in sp["tool"]
    with pytest.raises(UnsupportedOperation):
        build_call("tiktok", t, "pause_ad", "a1", {})  # family unknown -> refused, never guessed
    with pytest.raises(UnsupportedOperation):
        build_call("tiktok", t, "duplicate_ad_to_campaign", "a1", {"family": "standard", "destination_ad_set_id": "g"})


# 19
def test_19_tiktok_cbo_budget_targets_campaign_level(tk):
    _key, t = tk
    c = build_call("tiktok", t, "increase_campaign_budget", "t800",
                   {"family": "standard", "old_budget": 100, "new_budget": 110})
    assert c["match"]["tool_name"] == "campaign_update"
    with pytest.raises((UnsupportedOperation, InvalidActionParams)):
        build_call("tiktok", t, "increase_budget", "g1", {"family": "standard", "level": "ad_set", "old_budget": 50,
                                                          "new_budget": 60, "parent_is_cbo": True})


# 20
def test_20_every_creation_passes_budget_validation(conn, acct, cfg, rules):
    settings.set_account_mode(conn, acct, "supervised")
    a = actions.plan(conn, acct, "create_ad_set", "900", {"campaign_id": "900"}, rules, "c", now=NOW)
    assert a["status"] == "planned" and not a["match_json"]  # needs a concrete spec first
    spec = {"campaign_id": "900", "ad_set_name": "T1", "billing_event": "IMPRESSIONS",
            "optimization_goal": "OFFSITE_CONVERSIONS", "targeting": "{}", "daily_budget": 900000}  # 9000/day
    s = actions.specify(conn, a["action_id"], spec, rules, NOW)
    assert s["status"] == "blocked" and "budget" in s["block_reasons"].lower()


# 21
def test_21_simultaneous_launches_cannot_exceed_limits(conn, acct, cfg, rules):
    settings.set_account_mode(conn, acct, "supervised")
    cfg = copy.deepcopy(cfg)
    cfg["budget_limits"]["max_total_daily_budget"] = 7000  # current exposure in the fixture snapshot: 1300/day
    accounts.update_account(conn, acct, cfg)
    each = 4000  # each launch alone fits; both together exceed the account limit
    outs = []
    for i in range(2):
        a = actions.plan(conn, acct, "create_ad_set", "900", {"campaign_id": "900", "n": i}, rules, f"c{i}", now=NOW)
        spec = {"campaign_id": "900", "ad_set_name": f"T{i}", "billing_event": "IMPRESSIONS",
                "optimization_goal": "OFFSITE_CONVERSIONS", "targeting": "{}", "daily_budget": each * 100}
        outs.append(actions.specify(conn, a["action_id"], spec, rules, NOW))
    assert outs[0]["status"] == "planned", outs[0]["block_reasons"]
    assert outs[1]["status"] == "blocked"


# 22
def test_22_exact_parameter_validation_rejects_changes(conn, acct, cfg, rules):
    with pytest.raises(InvalidActionParams):
        build_call("meta", cfg, "create_ad", "9001", {"tool_input": {"ad_set_id": "9001", "ad_name": "x",
                                                                     "adset_spec": {"daily_budget": 1}}})
    with pytest.raises(InvalidActionParams):
        build_call("meta", cfg, "create_campaign", "x", {"tool_input": {"campaign_name": "x", "objective": "OUTCOME_SALES",
                                                                        "buying_type": "AUCTION", "ad_account_id": "999"}})
    settings.set_account_mode(conn, acct, "autonomous")
    seed_verdict(conn, acct, "2001")
    a = actions.plan(conn, acct, "pause_ad", "2001", {"reason_code": "performance"}, rules, "h", now=NOW)
    tin = call_input(a)
    tin["fields"] = json.dumps({"status": "PAUSED", "daily_budget": 1})
    assert actions.authorize_tool_call(conn, a["tool_name"], tin, cfg["account_id"], NOW)[0] is False


# 23
def test_23_stale_approvals_cannot_dispatch(conn, acct, cfg, rules):
    settings.set_account_mode(conn, acct, "autonomous")
    seed_verdict(conn, acct, "2001")
    a = actions.plan(conn, acct, "pause_ad", "2001", {"reason_code": "performance"}, rules, "h", now=NOW)
    later = NOW + timedelta(hours=7)  # snapshot older than the 6h freshness limit
    ok, why, _ = actions.authorize_tool_call(conn, a["tool_name"], call_input(a), cfg["account_id"], later)
    assert not ok
    way_later = NOW + timedelta(days=3)  # past approval TTL
    refresh_snapshot(conn, acct, way_later)
    ok2, _, _ = actions.authorize_tool_call(conn, a["tool_name"], call_input(a), cfg["account_id"], way_later)
    assert not ok2


# 24
def test_24_dry_run_blocks_all_subordinate_writes(conn, acct, rules):
    settings.set_account_mode(conn, acct, "autonomous")
    ctx = ctxmod.create(conn, acct, "weekly", force_dry_run=True, now=NOW)
    assert ctx.writes_allowed is False
    seed_verdict(conn, acct, "2001")
    for a_type, target, params in [
        ("pause_ad", "2001", {"reason_code": "performance"}),
        ("duplicate_ad_to_campaign", "3001", {"destination_ad_set_id": "8001"}),
        ("increase_budget", "800", {"level": "campaign", "old_budget": 1000, "new_budget": 1100,
                                    "account_total_daily_budget": 5000}),
        ("create_campaign", "new", {}), ("create_ad_set", "900", {"campaign_id": "900"}),
        ("upload_creative", "c1", {}), ("enable_ad", "2001", {})]:
        a = actions.plan(conn, acct, a_type, target, params, rules, "dry", now=NOW, context=ctx)
        assert a["status"] in ("simulated", "blocked"), (a_type, a["status"])
        if a["match_json"]:
            assert actions.authorize_tool_call(conn, a["tool_name"], call_input(a), "1234567890", NOW)[0] is False


# 25
def test_25_emergency_propagates_into_creative_testing(conn, acct, rules):
    settings.set_account_mode(conn, acct, "autonomous")
    ctx = ctxmod.create(conn, acct, "testing", emergency=True, now=NOW)
    assert "no_new_tests" in ctx.restrictions
    a = actions.plan(conn, acct, "create_ad", "9001", {"ad_set_id": "9001"}, rules, "e", now=NOW, context=ctx)
    assert a["status"] == "blocked" and "emergency" in a["block_reasons"]
    b = actions.plan(conn, acct, "upload_creative", "c9", {}, rules, "e", now=NOW, context=ctx)
    assert b["status"] == "blocked"


# 26
def test_26_locks_held_during_external_writes(conn, acct, cfg, rules):
    settings.set_account_mode(conn, acct, "autonomous")
    r = runmod.start(conn, acct, "weekly", now=NOW)
    ctx = ctxmod.load(conn, r["context"]["run_id"])
    with pytest.raises(locks.LockBusy):  # a concurrent daily/weekly run cannot start
        runmod.start(conn, acct, "monitor", now=NOW)
    seed_verdict(conn, acct, "2001")
    a = actions.plan(conn, acct, "pause_ad", "2001", {"reason_code": "performance"}, rules, "L", now=NOW, context=ctx)
    assert a["status"] == "approved"
    runmod.finish(conn, ctx.run_id)
    ok, why, _ = actions.authorize_tool_call(conn, a["tool_name"], call_input(a), cfg["account_id"], NOW)
    assert not ok and "lock" in why
    # heartbeat keeps a long run alive; a crashed run's lock expires and is recovered
    r2 = runmod.start(conn, acct, "weekly", now=NOW)
    runmod.stage(conn, r2["context"]["run_id"], "upload", now=NOW + timedelta(minutes=100))
    with pytest.raises(locks.LockBusy):
        runmod.start(conn, acct, "monitor", now=NOW + timedelta(minutes=150))
    r3 = runmod.start(conn, acct, "monitor", now=NOW + timedelta(minutes=400))
    assert r3["context"]["run_id"] != r2["context"]["run_id"]


# 27
def test_27_failed_executions_reconciled_before_retry(conn, acct, cfg, rules):
    settings.set_account_mode(conn, acct, "autonomous")
    seed_verdict(conn, acct, "2001")
    a = actions.plan(conn, acct, "pause_ad", "2001", {"reason_code": "performance"}, rules, "R", now=NOW)
    ok, _, aid = actions.authorize_tool_call(conn, a["tool_name"], call_input(a), cfg["account_id"], NOW)
    assert ok  # dispatched, then the process "crashes" before recording the outcome
    out = run_cycle(conn, acct, snapshot(acct, []), now=NOW, cycle_id="after-crash")
    assert out["summary"]["writes_enabled"] is False
    actions.reconcile(conn, aid, observed_applied=True, observed={"status": "PAUSED"}, now=NOW)
    assert not actions.unreconciled(conn, acct)


# 28
def test_28_cbo_creation_registered_and_reused(conn, acct, cfg, rules):
    from ai_media_buyer.discovery.campaigns import managed_role
    settings.set_account_mode(conn, acct, "supervised")
    cfg = copy.deepcopy(cfg)
    cfg["structure"]["allow_create_cbo"] = True
    accounts.update_account(conn, acct, cfg)
    a = actions.plan(conn, acct, "create_campaign", "new-cbo", {"budget_type": "CBO"}, rules, "cbo", now=NOW)
    spec = {"campaign_name": "CBO | SCALING | Serum | PH", "objective": "OUTCOME_SALES", "buying_type": "AUCTION",
            "campaign_daily_budget": 100000}
    s = actions.specify(conn, a["action_id"], spec, rules, NOW)
    assert s["status"] == "planned", s["block_reasons"]
    actions.approve(conn, a["action_id"], "user", rules, NOW)
    refresh_snapshot(conn, acct, NOW)
    ok, why, aid = actions.authorize_tool_call(conn, s["tool_name"], call_input(dict(s, match_json=conn.execute(
        "SELECT match_json FROM actions WHERE action_id=?", (a["action_id"],)).fetchone()[0])), cfg["account_id"], NOW)
    assert ok, why
    with pytest.raises(ValueError):
        actions.complete(conn, aid, True, {}, NOW)  # needs the verified new campaign id
    actions.complete(conn, aid, True, {"new_campaign_id": "555"}, NOW)
    assert managed_role(conn, acct, "555") == "CBO_SCALING"


# 29
def test_29_tiktok_recreation_creates_migration_record(conn, tk, rules):
    key, t = tk
    s = {"account_key": key, "account_total_daily_budget": 5000,
         "campaigns": [{"campaign_id": "t900", "budget_type": "ABO", "family": "standard"},
                       {"campaign_id": "t800", "budget_type": "CBO", "family": "standard", "daily_budget": 1000}],
         "ad_sets": [{"ad_set_id": "g900", "campaign_id": "t900", "daily_budget": 50, "family": "standard"},
                     {"ad_set_id": "g800", "campaign_id": "t800", "family": "standard"}],
         "ads": [{"ad_id": "ta1", "ad_set_id": "g900", "campaign_id": "t900", "family": "standard"}]}
    _snap_store(conn, key, s)
    verify_caps(conn, key)
    settings.set_account_mode(conn, key, "supervised")
    seed_verdict(conn, key, "ta1", "SCALING_WINNER")
    a = actions.plan(conn, key, "recreate_ad", "ta1", {"family": "standard", "destination_ad_group_id": "g800"},
                     rules, "m", now=NOW)
    assert a["status"] in ("planned", "blocked")
    conn.execute("UPDATE actions SET status='dispatched' WHERE action_id=?", (a["action_id"],))
    conn.commit()
    actions.complete(conn, a["action_id"], True, {"new_ad_id": "ta-copy"}, NOW)
    row = conn.execute("SELECT * FROM migration_registry WHERE account_key=? AND original_ad_id='ta1'", (key,)).fetchone()
    assert row and row["duplicated_ad_id"] == "ta-copy" and row["duplication_method"] == "recreate"


# 30
def test_30_post_migration_rollback_when_authorized(conn, acct, rules):
    conn.execute("INSERT INTO migration_registry(account_key,original_ad_id,duplicated_ad_id,destination_ad_set_id,"
                 "duplicated_at,status,updated_at,original_paused_at,rollback_status) VALUES (?,?,?,?,?,?,?,?,?)",
                 (acct, "2001", "8888", "8001", NOW.isoformat(), "MIGRATION_COMPLETE", NOW.isoformat(),
                  NOW.isoformat(), "monitoring"))
    conn.commit()
    settings.set_account_mode(conn, acct, "supervised")
    a = actions.plan(conn, acct, "enable_ad", "2001", {"reason_code": "migration_rollback"}, rules, "rb", now=NOW)
    assert a["status"] in ("planned", "approved")
    conn.execute("UPDATE actions SET status='dispatched' WHERE action_id=?", (a["action_id"],))
    conn.commit()
    actions.complete(conn, a["action_id"], True, {"status": "ACTIVE"}, NOW)
    row = conn.execute("SELECT rollback_status FROM migration_registry WHERE account_key=? AND original_ad_id='2001'",
                       (acct,)).fetchone()
    assert row["rollback_status"].upper() == "ROLLED_BACK"


# 31
def test_31_windows_launchers_and_timezone():
    for f in ("scripts/amb.cmd", "scripts/amb.ps1", "scripts/pyrun"):
        assert (ROOT / f).exists()
    assert "py -3" in (ROOT / "scripts/pyrun").read_text()
    hooks = json.loads((ROOT / "hooks/hooks.json").read_text())
    cmd = hooks["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert "python3 " not in cmd and "pyrun" in cmd
    # Manila conversion without relying on the system tz database
    assert schedule.utc_cron("ai-media-buyer-weekly") == "0 16 * * 5"
    sat = datetime(2026, 12, 11, 16, 0, tzinfo=timezone.utc).astimezone(get_tz("Asia/Manila"))
    assert (sat.weekday(), sat.hour) == (5, 0)


# 32
def test_32_scheduled_tasks_load_correct_persistent_state(home, conn, acct):
    env_home = str(home)
    p = subprocess.run([sys.executable, str(ROOT / "scripts/amb.py"), "status"], capture_output=True, text=True,
                       env={"AMB_HOME": env_home, "PATH": "/usr/bin:/bin"}, timeout=60)
    data = json.loads(p.stdout)
    assert data["state_db"].startswith(env_home) and data["accounts"][0]["account_key"] == acct
    st = heartbeat.status(conn, acct, NOW)
    assert all(s["verified"] is False for s in st)  # never claimed without a heartbeat
    r = runmod.start(conn, acct, "weekly", origin="scheduled", now=NOW + timedelta(minutes=5))
    runmod.finish(conn, r["context"]["run_id"], now=NOW + timedelta(minutes=30))
    wk = [s for s in heartbeat.status(conn, acct, NOW + timedelta(hours=1)) if s["schedule"] == "ai-media-buyer-weekly"][0]
    assert wk["verified"] and wk["last_succeeded"]


# 33
def test_33_upgrade_preserves_history(tmp_path, monkeypatch):
    import sqlite3
    monkeypatch.setenv("AMB_HOME", str(tmp_path / "v1"))
    path = db.db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # build a genuine v1.0.0 database (migrations 1-2 only) holding v1 data
    raw = sqlite3.connect(str(path), isolation_level=None)
    raw.row_factory = sqlite3.Row
    db.migrate(raw, db.MIGRATIONS[:2])
    cfg = copy.deepcopy(BASE_CFG)
    raw.execute("INSERT INTO accounts(account_key,platform,account_id,display_name,status,config_json,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?)", ("meta:1234567890", "meta", "1234567890", "S", "active", json.dumps(cfg),
                                             NOW.isoformat(), NOW.isoformat()))
    raw.execute("INSERT INTO creatives(creative_uid,account_key,drive_file_id,drive_folder_id,sha256,status,created_at,updated_at) "
                "VALUES ('u1','meta:1234567890','f1',?,?,'tested',?,?)", (FOLDER, "c" * 64, NOW.isoformat(), NOW.isoformat()))
    raw.close()
    c2 = db.connect()  # plugin upgrade: v2 migrations + backfill run once
    row = c2.execute("SELECT * FROM creatives WHERE creative_uid='u1'").fetchone()
    assert row["sha256"] == "c" * 64 and row["lifecycle"] == "TESTED"
    assert registry.eligible_for_testing(c2, "meta:1234567890", "u1")[0] is False
    assert {r["version"] for r in c2.execute("SELECT version FROM schema_migrations")} >= {1, 2, 3, 4}
    from ai_media_buyer.discovery.campaigns import managed_role
    assert managed_role(c2, "meta:1234567890", "900") == "ABO_TESTING"  # v1 structure carried over
    c2.close()
    c3 = db.connect()  # idempotent re-open
    assert c3.execute("SELECT COUNT(*) FROM creatives").fetchone()[0] == 1


# 34
def test_34_connector_schema_change_blocks_writes(conn, acct):
    scope = runtime_caps.scope_for("meta", "1234567890")
    runtime_caps.record(conn, scope, "pause_ad", "mcp__FACEBOOK_ADS__ads_update_entity", runtime_caps.AVAILABLE,
                        schema={"properties": {"entity_id": {}}})
    runtime_caps.record(conn, scope, "pause_ad", "mcp__FACEBOOK_ADS__ads_update_entity", runtime_caps.AVAILABLE,
                        schema={"properties": {"entity_id": {}, "new_required": {}}})
    assert runtime_caps.get(conn, scope, "pause_ad")["state"] == runtime_caps.SCHEMA_CHANGED
    for autonomous in (True, False):
        assert runtime_caps.check_write(conn, "meta", "1234567890", "pause_ad", autonomous)[0] is False


# 35
def test_35_unattended_testing_only_within_permissions(conn, acct, rules):
    settings.set_account_mode(conn, acct, "autonomous")
    with pytest.raises(autonomy.GrantError):
        autonomy.grant(conn, acct, ["create_ad"], "user")  # no dry run yet
    with pytest.raises(autonomy.GrantError):
        autonomy.grant(conn, acct, ["targeting_change"], "user", require_dry_run=False)
    ctx = ctxmod.create(conn, acct, "dry_run", now=NOW)
    ctxmod.finish(conn, ctx.run_id)
    g = autonomy.grant(conn, acct, ["upload_creative", "create_ad", "pause_ad"], "user")
    assert autonomy.covers(conn, acct, "create_ad") and not autonomy.covers(conn, acct, "create_campaign")
    a = actions.plan(conn, acct, "create_campaign", "x", {"budget_type": "CBO"}, rules, "u", now=NOW)
    assert a["status"] in ("planned", "blocked")  # never auto-approved outside the grant
    assert g["grant_id"]


# 36
def test_36_approvals_invalidated_after_config_change(conn, acct, cfg, rules):
    settings.set_account_mode(conn, acct, "autonomous")
    seed_verdict(conn, acct, "2001")
    a = actions.plan(conn, acct, "pause_ad", "2001", {"reason_code": "performance"}, rules, "h", now=NOW)
    assert a["status"] == "approved"
    cfg = copy.deepcopy(cfg)
    cfg["targets"]["target_cost_per_result"] = cfg["targets"]["target_cost_per_result"] * 2
    accounts.update_account(conn, acct, cfg)
    st = conn.execute("SELECT status FROM actions WHERE action_id=?", (a["action_id"],)).fetchone()["status"]
    assert st == "expired"
    assert actions.authorize_tool_call(conn, a["tool_name"], call_input(a), cfg["account_id"], NOW)[0] is False


# 37
def test_37_repository_contains_no_sensitive_runtime_config():
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    banned = (".sqlite3", ".db", ".env", "credentials", "token", ".pem", ".key")
    assert not [f for f in tracked if any(b in f.lower() for b in banned) and not f.startswith("tests/")]
    assert not [f for f in tracked if f.startswith(("accounts/", "reports/", "runtime/"))]
    import re
    pat = re.compile(r"(EAA[A-Za-z0-9]{40,}|ya29\.[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{30,}|AKIA[0-9A-Z]{16}|"
                     r"-----BEGIN [A-Z ]*PRIVATE KEY-----)")
    hits = []
    for f in tracked:
        p = ROOT / f
        if p.is_file() and p.stat().st_size < 2_000_000:
            try:
                if pat.search(p.read_text(errors="ignore")):
                    hits.append(f)
            except OSError:
                pass
    assert not hits
