"""Hook, CLI and end-to-end dry-run simulation with mocked connector data."""
import json
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from ai_media_buyer.campaign_management import accounts, actions
from ai_media_buyer.constants import Classification as C
from ai_media_buyer.decision_engine.classifier import classify
from ai_media_buyer.decision_engine.cycle import CycleBlocked, run_cycle
from ai_media_buyer.storage import db, settings
from ai_media_buyer.validation.schema import validate_account_config

from conftest import refresh_snapshot, NOW, ROOT, call_input, days_back, make_ad, seed_snapshot, seed_verdict, snapshot, winner_daily

HOOK = ROOT / "hooks" / "write_guard.py"
AMB = ROOT / "scripts" / "amb.py"


def run_hook(payload, home):
    env = dict(os.environ, AMB_HOME=str(home))
    p = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=30)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)["hookSpecificOutput"] if p.stdout.strip() else None


def amb(home, *args):
    env = dict(os.environ, AMB_HOME=str(home))
    p = subprocess.run([sys.executable, str(AMB), *args], capture_output=True, text=True, env=env, timeout=60)
    return p.returncode, p.stdout, p.stderr


# ------------------------------------------------------------------ hook
def test_hook_denies_unplanned_meta_write(conn, acct, cfg, home):
    out = run_hook({"tool_name": "mcp__FACEBOOK_ADS__ads_update_entity",
                    "tool_input": {"ad_account_id": cfg["account_id"], "entity_id": "1", "entity_type": "ad",
                                   "fields": "{\"daily_budget\": 999999}"}}, home)
    assert out["permissionDecision"] == "deny"


def test_hook_allows_exact_approved_write_once(conn, acct, cfg, rules, home):
    settings.set_account_mode(conn, acct, "autonomous")
    seed_verdict(conn, acct, "2001")
    a = actions.plan(conn, acct, "pause_ad", "2001", {"reason_code": "performance"}, rules, "h")
    tin = call_input(a)
    tin["client_conversation_id"] = "ABCDEFGHIJKLMNOPQRST"  # extra connector bookkeeping fields are fine
    refresh_snapshot(conn, acct)  # dispatch revalidates against a fresh platform snapshot
    # a differently-prefixed connector name (e.g. claude.ai connector) is recognised too
    first = run_hook({"tool_name": "mcp__claude_ai_FACEBOOK_ADS__ads_update_entity", "tool_input": tin}, home)
    assert first["permissionDecision"] == "allow", first
    second = run_hook({"tool_name": "mcp__FACEBOOK_ADS__ads_update_entity", "tool_input": tin}, home)
    assert second["permissionDecision"] == "deny"


def test_hook_tiktok_and_gateway(conn, cfg, home):
    w = run_hook({"tool_name": "mcp__TikTok_for_Business__smart_plus_adgroup_budget_update",
                  "tool_input": {"advertiser_id": "1", "budget": [{"adgroup_id": "2", "budget": 9e9}]}}, home)
    assert w["permissionDecision"] == "deny"
    g = run_hook({"tool_name": "mcp__TikTok_for_Business__tool_execute",
                  "tool_input": {"tool_name": "file_video_ad_upload", "params": {"advertiser_id": "1"}}}, home)
    assert g["permissionDecision"] == "deny"
    assert run_hook({"tool_name": "mcp__TikTok_for_Business__report_integrated_get", "tool_input": {}}, home) is None
    assert run_hook({"tool_name": "mcp__FACEBOOK_ADS__ads_get_ad_entities", "tool_input": {}}, home) is None


def test_hook_asks_for_drive_changes_and_authority_commands(home):
    assert run_hook({"tool_name": "mcp__Google_Drive__trash_file", "tool_input": {"fileId": "x"}}, home)["permissionDecision"] == "ask"
    assert run_hook({"tool_name": "mcp__Google_Drive__get_file_metadata", "tool_input": {"fileId": "x"}}, home) is None
    for cmd in ["${CLAUDE_PLUGIN_ROOT}/scripts/amb action approve abc", "scripts/amb mode meta:1 autonomous",
                "amb kill-switch off", "amb permissions set meta:1 p.json", "sqlite3 ~/.ai-media-buyer-pro/state.sqlite3",
                "AMB_HOME=/tmp/x amb status"]:
        assert run_hook({"tool_name": "Bash", "tool_input": {"command": cmd}}, home)["permissionDecision"] == "ask", cmd
    for cmd in ["python3 -c 'from ai_media_buyer.storage import settings'", "cat ~/.ai-media-buyer-pro/state.json"]:
        assert run_hook({"tool_name": "Bash", "tool_input": {"command": cmd}}, home)["permissionDecision"] == "ask", cmd
    assert run_hook({"tool_name": "Write", "tool_input": {"file_path": "/tmp/x.py", "content": "import ai_media_buyer"}},
                    home)["permissionDecision"] == "ask"
    assert run_hook({"tool_name": "Write", "tool_input": {"file_path": "/tmp/notes.md", "content": "hello"}}, home) is None
    for cmd in ["amb kill-switch on", "amb status", "amb mode meta:1 dry_run", "ls -la",
                "cat ~/.ai-media-buyer-pro/reports/meta_1/r.md", "amb cycle meta:1 --snapshot ~/.ai-media-buyer-pro/tmp/s.json"]:
        assert run_hook({"tool_name": "Bash", "tool_input": {"command": cmd}}, home) is None, cmd


def test_hook_fails_closed_on_garbage(home):
    p = subprocess.run([sys.executable, str(HOOK)], input="not json", capture_output=True, text=True,
                       env=dict(os.environ, AMB_HOME=str(home)))
    assert json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


# ------------------------------------------------------------------ CLI
def test_cli_onboarding_backup_restore(tmp_path, home, cfg):
    f = tmp_path / "acct.json"
    f.write_text(json.dumps(cfg))
    rc, out, _ = amb(home, "account", "validate", str(f))
    assert rc == 0 and json.loads(out)["valid"]
    rc, out, _ = amb(home, "account", "add", str(f))
    assert rc == 0 and json.loads(out)["mode"] == "dry_run"
    rc, out, _ = amb(home, "account", "add", str(f))
    assert rc == 2 and "already exists" in out
    rc, out, _ = amb(home, "backup")
    bk = json.loads(out)["backup"]
    rc, out, _ = amb(home, "account", "suspend", "meta:1234567890")
    rc, out, _ = amb(home, "restore", bk)
    assert rc == 0
    rc, out, _ = amb(home, "account", "list")
    assert json.loads(out)[0]["status"] == "active"
    rc, out, _ = amb(home, "schedule", "show")
    assert json.loads(out)["ai-media-buyer-weekly"]["utc_cron"] == "0 16 * * 5"
    rc, out, _ = amb(home, "--now", NOW.isoformat(), "eligibility", "--timestamps",
                     json.dumps({"created_time": "2026-12-01T10:00:00+08:00", "first_delivery_time": "2026-12-01T10:00:00+08:00"}))
    assert json.loads(out)["eligible"] is True


def test_restore_rejects_non_backup(tmp_path, home):
    junk = tmp_path / "junk.sqlite3"
    import sqlite3
    sqlite3.connect(str(junk)).execute("CREATE TABLE x(a)")
    with pytest.raises(ValueError):
        db.restore(junk)


def test_config_validation_rejects_urls_and_bad_limits(cfg):
    bad = json.loads(json.dumps(cfg))
    bad["creative_source"]["drive_folder_id"] = "https://drive.google.com/drive/folders/abc"
    assert validate_account_config(bad)
    bad2 = json.loads(json.dumps(cfg))
    bad2["budget_limits"]["max_daily_budget_per_entity"] = 999999
    assert validate_account_config(bad2)
    bad3 = json.loads(json.dumps(cfg))
    bad3["access_token"] = "EAAxxx"
    assert any("unknown field" in e for e in validate_account_config(bad3))


# ------------------------------------------------------------------ rules
def test_fatigue_is_diagnostic_not_paused(conn, acct, cfg, rules):
    daily = days_back(14, per_day=lambda i: {"spend": 300, "results": 3 if i < 7 else 1.6, "revenue": 3000 if i < 7 else 1200})
    ad = make_ad(daily=daily)
    v = classify(ad, cfg, rules, NOW, set(), {"classification": "SCALING_WINNER"})
    assert v.classification == C.FATIGUED and not v.pause_allowed


def test_last_active_ad_in_group_needs_approval(conn, acct, cfg, rules):
    settings.set_account_mode(conn, acct, "autonomous")
    loser = make_ad("2001", daily=days_back(10, per_day={"spend": 200, "results": 0}))
    out = run_cycle(conn, acct, snapshot(acct, [loser]), now=NOW)
    assert out["actions"][0]["status"] == "planned" and out["actions"][0]["requires_separate_auth"] == 1


def test_isolated_bad_day_not_confirmed_loser(cfg, rules):
    daily = winner_daily(10)
    daily[-1].update({"spend": 2000, "results": 1, "revenue": 300})
    v = classify(make_ad(daily=daily), cfg, rules, NOW)
    assert v.classification != C.CONFIRMED_LOSER


def test_immature_heavy_spender_is_potential_not_confirmed(cfg, rules):
    v = classify(make_ad(created_days_ago=4, daily=days_back(4, per_day={"spend": 500, "results": 0})), cfg, rules, NOW)
    assert v.classification == C.POTENTIAL_LOSER and not v.pause_allowed and v.flags


def test_creative_already_in_cbo_not_duplicated(conn, acct, cfg, rules):
    settings.set_account_mode(conn, acct, "autonomous")
    w = make_ad("3001", daily=winner_daily(10), assets=["vid-1"])
    in_cbo = make_ad("8100", campaign_id="800", ad_set_id="8001", budget_type="CBO", daily=winner_daily(10), assets=["vid-1"])
    snap = snapshot(acct, [w, in_cbo], campaigns=[{"campaign_id": "800", "budget_type": "CBO", "daily_budget": 3000,
                    "destination_ad_set_id": "8001", "destination_active_ads": 1}])
    out = run_cycle(conn, acct, snap, now=NOW)
    assert not any(a["action_type"] == "duplicate_ad_to_campaign" for a in out["actions"])
    m = [x for x in out["migrations"] if x["ad_id"] == "3001"][0]
    assert m["conditions"]["A6_creative_not_already_in_cbo"] == "FAIL"


def test_monitor_is_read_only(conn, acct, cfg, rules):
    settings.set_account_mode(conn, acct, "autonomous")
    ads = [make_ad("2001", daily=days_back(10, per_day={"spend": 200, "results": 0})), make_ad("2002", daily=winner_daily(3))]
    out = run_cycle(conn, acct, snapshot(acct, ads), kind="monitor", now=NOW)
    assert out["actions"] == [] and out["skipped"]


def test_scheduled_run_outside_catch_up_window_is_read_only(conn, acct, cfg, rules):
    settings.set_account_mode(conn, acct, "autonomous")
    ads = [make_ad("2001", daily=days_back(10, per_day={"spend": 200, "results": 0})), make_ad("2002", daily=winner_daily(3))]
    late = NOW + timedelta(hours=30)
    out = run_cycle(conn, acct, snapshot(acct, ads), now=late, scheduled=True)
    assert out["actions"] == []
    ok = run_cycle(conn, acct, snapshot(acct, ads), now=NOW + timedelta(minutes=5), scheduled=True, cycle_id="w")
    assert ok["actions"]


def test_spend_spike_blocks_scaling_and_records_incident(conn, acct, cfg, rules):
    settings.set_account_mode(conn, acct, "autonomous")
    acc_daily = days_back(8, per_day=lambda i: {"spend": 1000 if i < 7 else 2500, "results": 5})
    camp = days_back(7, per_day={"spend": 1000, "results": 4, "revenue": 4000})
    snap = snapshot(acct, [], account_daily=acc_daily, campaign_daily={"800": camp},
                    campaigns=[{"campaign_id": "800", "budget_type": "CBO", "daily_budget": 1000}])
    out = run_cycle(conn, acct, snap, now=NOW)
    assert out["incidents"] and not any(a["action_type"] == "increase_budget" for a in out["actions"])
    snap["account_daily"] = days_back(8, per_day={"spend": 1000, "results": 5})
    out = run_cycle(conn, acct, snap, now=NOW, cycle_id="ok")
    inc = [a for a in out["actions"] if a["action_type"] == "increase_budget"]
    assert inc and inc[0]["status"] == "approved" and json.loads(inc[0]["params_json"])["new_budget"] == 1150


def test_budget_change_interval_enforced(conn, acct, cfg, rules):
    settings.set_account_mode(conn, acct, "autonomous")
    seed_snapshot(conn, acct, [{"campaign_id": "800", "daily_budget": 1000}])
    a = actions.plan(conn, acct, "increase_budget", "800", {"level": "campaign", "old_budget": 1000, "new_budget": 1100,
                     "account_total_daily_budget": 5000}, rules, "w1", now=NOW)
    ok, _, aid = actions.authorize_tool_call(conn, a["tool_name"], call_input(a), cfg["account_id"], NOW)
    actions.complete(conn, aid, True, {"verified_daily_budget": 110000}, NOW)
    seed_snapshot(conn, acct, [{"campaign_id": "800", "daily_budget": 1100}], total=5100)
    b = actions.plan(conn, acct, "increase_budget", "800", {"level": "campaign", "old_budget": 1100, "new_budget": 1200,
                     "account_total_daily_budget": 5100}, rules, "w2", now=NOW + timedelta(days=3))
    assert b["status"] == "blocked" and "less than 7 days" in b["block_reasons"]


def test_snapshot_for_other_account_rejected(conn, acct):
    with pytest.raises(CycleBlocked):
        run_cycle(conn, acct, snapshot("meta:999", []), now=NOW)


# ------------------------------------------------------------------ simulation
def test_full_multi_account_dry_run_simulation(conn, cfg, rules, home):
    meta = accounts.add_account(conn, cfg)
    tk = dict(cfg, platform="tiktok", account_id="7000000000001", display_name="Synthetic TikTok Shop",
              creative_source={"drive_folder_id": "FOLDERTTTT0000000009"})
    tiktok = accounts.add_account(conn, tk)
    meta_ads = [
        make_ad("1", created_days_ago=3, daily=winner_daily(3)),                                  # learning
        make_ad("2", daily=days_back(10, per_day={"spend": 200, "results": 0})),                 # loser
        make_ad("3", daily=winner_daily(10)),                                                    # winner
        make_ad("4", campaign_id="700", daily=days_back(10, per_day={"spend": 200, "results": 0})),  # protected
        make_ad("5", daily=days_back(10, per_day={"spend": 30, "results": 0})),                  # insufficient
        make_ad("6", status="DISAPPROVED"),                                                      # delivery issue
    ]
    meta_snap = snapshot(meta, meta_ads, campaigns=[{"campaign_id": "800", "budget_type": "CBO", "daily_budget": 3000,
                         "destination_ad_set_id": "8001", "destination_active_ads": 2}])
    tk_snap = snapshot(tiktok, [make_ad("t1", daily=winner_daily(10)),
                                make_ad("t2", ad_set_id="t-g2", daily=days_back(10, per_day={"spend": 200, "results": 0}))],
                       campaigns=[{"campaign_id": "800", "budget_type": "CBO", "daily_budget": 3000,
                                   "destination_ad_set_id": "8001", "destination_active_ads": 2}])
    from ai_media_buyer.reporting import report
    for key, snap in ((meta, meta_snap), (tiktok, tk_snap)):
        out = run_cycle(conn, key, snap, now=NOW)
        assert out["mode"] == "dry_run"
        assert all(a["status"] in ("simulated", "blocked") for a in out["actions"])
        text = report.render(out, accounts.get_account(conn, key)["display_name"], NOW)
        assert "DRY RUN" in text
        path = report.save(text, key, "weekly", NOW)
        assert path.exists() and str(home) in str(path)
    cls = {v["ad_id"]: v["classification"] for v in run_cycle(conn, meta, meta_snap, now=NOW, cycle_id="again")["verdicts"]}
    assert cls == {"1": "LEARNING_PROTECTED", "2": "CONFIRMED_LOSER", "3": "SCALING_WINNER", "4": "PROTECTED",
                   "5": "INSUFFICIENT_DATA", "6": "DELIVERY_ISSUE"}
    # nothing simulated can ever pass the hook
    for a in actions.list_actions(conn):
        if a["match_json"]:
            assert not actions.authorize_tool_call(conn, a["tool_name"], call_input(a),
                                                   a["account_key"].split(":")[1], NOW)[0]
    # TikTok has no copy tool -> reported, not simulated as a duplicate
    tk_actions = actions.list_actions(conn, tiktok)
    assert not any(a["action_type"] == "duplicate_ad_to_campaign" for a in tk_actions)
    # accounts stay isolated
    assert {a["account_key"] for a in actions.list_actions(conn, meta)} == {meta}
