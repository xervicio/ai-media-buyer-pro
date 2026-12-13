"""Weekly / monitoring cycle for ONE account.

snapshot (normalized connector data) in -> classifications, migration checks,
validated action plan, incidents and a report out. No platform calls happen
here: Claude executes approved actions through MCP tools afterwards, and the
PreToolUse hook re-checks each call against this plan.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

from ai_media_buyer.adapters.normalize import mark_quality
from ai_media_buyer.analytics.metrics import DataQualityError, aggregate, safe_div
from ai_media_buyer.campaign_management import actions as act
from ai_media_buyer.campaign_management.accounts import get_account
from ai_media_buyer.constants import Classification as C
from ai_media_buyer.decision_engine import destination, migration, scaling
from ai_media_buyer.discovery.campaigns import managed_role
from ai_media_buyer.decision_engine.classifier import classify
from ai_media_buyer.risk_management import locks
from ai_media_buyer.risk_management.guard import lineage, load_permissions
from ai_media_buyer.scheduling.schedule import SCHEDULES, next_run
from ai_media_buyer.storage import settings
from ai_media_buyer.storage.db import log_event, now_iso, tx
from ai_media_buyer.util import canonical_json, get_tz, sha256_hex
from ai_media_buyer.validation.schema import load_rules


class CycleBlocked(RuntimeError):
    pass


def _stored_state(conn, key, ad_id):
    row = conn.execute("SELECT classification, migration_state, migrated_ad_id FROM ad_state WHERE account_key=? AND ad_id=?",
                       (key, ad_id)).fetchone()
    return dict(row) if row else {}


def in_catch_up_window(now: datetime, hours: float) -> bool:
    """True if `now` is within `hours` after the most recent scheduled weekly start."""
    last = next_run("ai-media-buyer-weekly", now) - timedelta(days=7)
    return timedelta(0) <= now - last <= timedelta(hours=hours)


def run_cycle(conn, account_key: str, snapshot: dict, kind: str = "weekly", now: datetime | None = None,
              cycle_id: str | None = None, read_only: bool = False, scheduled: bool = False, context=None) -> dict:
    """With `context` (an ExecutionContext from `amb run start`), the cycle runs
    inside that workflow's lock and immutable context: it does not take its
    own lock, and every planned action carries the context's run_id, mode and
    restrictions. Without it (legacy/one-shot), it takes a lock for itself."""
    now = now or datetime.now(timezone.utc)
    account = get_account(conn, account_key)
    cfg = account["config"]
    rules = load_rules(cfg.get("rules_override"))
    if snapshot.get("account_key") != account_key:
        raise CycleBlocked("snapshot belongs to a different account")
    if account["status"] != "active":
        raise CycleBlocked("account suspended")
    mode = settings.account_mode(conn, account_key)
    if context is not None:
        if context.account_key != account_key:
            raise CycleBlocked("execution context belongs to a different account")
        mode = context.mode
        read_only = read_only or context.read_only
        scheduled = scheduled or context.origin == "scheduled"
    # execution key: platform + account + workflow + reporting period (ISO week in Manila)
    if not cycle_id:
        local = now.astimezone(get_tz("Asia/Manila"))
        cycle_id = f"{kind}-{local:%G-W%V}" if kind == "weekly" else f"{kind}-{local:%Y-%m-%d}"
    if context is not None:
        run_id = context.run_id
        h = locks.live_holder(conn, account_key, now)
        if not h or h.get("run_id") != run_id:
            raise CycleBlocked("this run does not hold the account lock (start the run with `amb run start`)")
        owner = None
        locks.heartbeat(conn, account_key, h["owner"], stage="analysis", ttl_minutes=rules["locks"]["ttl_minutes"], now=now)
    else:
        run_id = uuid.uuid4().hex[:12]
        owner = locks.acquire(conn, account_key, rules["locks"]["ttl_minutes"], now=now)
    try:
        with tx(conn):
            conn.execute("INSERT OR REPLACE INTO run_log(run_id,account_key,kind,mode,started_at,status) VALUES (?,?,?,?,?,?)",
                         (run_id, account_key, kind, mode, now.isoformat(), "running"))
            conn.execute("INSERT INTO performance_snapshots(account_key,run_id,captured_at,sha256,snapshot_json) VALUES (?,?,?,?,?)",
                         (account_key, run_id, now.isoformat(), sha256_hex(canonical_json(snapshot)), canonical_json(snapshot)))
        out = _cycle(conn, account, cfg, rules, snapshot, now, cycle_id, mode, kind, read_only, scheduled, context)
        out.update({"run_id": run_id, "cycle_id": cycle_id, "mode": mode, "account_key": account_key, "kind": kind})
        with tx(conn):
            conn.execute("UPDATE run_log SET finished_at=?, status='ok', summary=? WHERE run_id=?",
                         (now_iso(), json.dumps(out["summary"]), run_id))
        return out
    except Exception as ex:
        with tx(conn):
            conn.execute("UPDATE run_log SET finished_at=?, status='error', summary=? WHERE run_id=?",
                         (now_iso(), json.dumps({"error": str(ex)[:500]}), run_id))
        raise
    finally:
        if owner:
            locks.release(conn, account_key, owner)


def _select_destination(ad: dict, scaling_campaign: dict, rules: dict, cfg: dict):
    """Automatic CBO destination: evaluate the campaign's discovered groups;
    fall back to a destination recorded during discovery/confirmation."""
    groups = scaling_campaign.get("groups")
    if groups:
        src = ad.get("delivery") or {}
        res = destination.evaluate(src, groups, rules.get("migration", {}).get("max_ads_per_destination_ad_set", 6),
                                   float(cfg["targets"]["target_cost_per_result"]))
        if res["decision"] == "use_existing":
            return str(res["group_id"]), res
        return None, res
    dest = scaling_campaign.get("destination_ad_set_id")
    if dest:
        return str(dest), {"decision": "use_existing", "group_id": dest}
    return None, {"decision": "none", "reason": "no destination group discovered in the CBO scaling campaign"}


def _incident(conn, key, now, severity, kind, detail):
    with tx(conn):
        conn.execute("INSERT INTO incidents(account_key,detected_at,severity,kind,detail) VALUES (?,?,?,?,?)",
                     (key, now.isoformat(), severity, kind, detail[:1000]))
        log_event(conn, "incident", f"{severity} {kind}: {detail}", key, "warning")


def _detect_emergencies(conn, key, snapshot, rules, cfg, now) -> list:
    out = []
    em = rules["emergency"]
    days = sorted(snapshot.get("account_daily") or [], key=lambda d: d["date"])
    if len(days) >= 8:
        last, base = days[-1], days[-8:-1]
        avg_spend = sum(d["spend"] for d in base) / 7
        avg_res = sum(d["results"] for d in base) / 7
        if avg_spend and (last["spend"] - avg_spend) / avg_spend * 100 >= em["spend_spike_pct"]:
            out.append(("critical", "spend_spike", f"last day spend {last['spend']} vs 7d avg {avg_spend:.2f}"))
        if avg_res and (avg_res - last["results"]) / avg_res * 100 >= em["conversion_collapse_pct"]:
            out.append(("critical", "conversion_collapse", f"last day results {last['results']} vs 7d avg {avg_res:.2f}"))
    if snapshot.get("tracking_healthy") is False:
        out.append(("critical", "tracking_unhealthy", "connector reports tracking/pixel problems"))
    for err in snapshot.get("connector_errors") or []:
        out.append(("critical", "connector_failure", str(err)[:300]))
    weekly_cap = cfg["budget_limits"].get("max_weekly_spend")
    if weekly_cap and days:
        wk = sum(d["spend"] for d in days[-7:])
        if wk > weekly_cap:
            out.append(("critical", "weekly_spend_exceeded", f"7d spend {wk} > approved {weekly_cap}"))
    for sev, kind, detail in out:
        _incident(conn, key, now, sev, kind, detail)
    return out


def _cycle(conn, account, cfg, rules, snapshot, now, cycle_id, mode, kind, read_only, scheduled, context=None):
    key = account["account_key"]
    platform = account["platform"]
    perms = load_permissions(conn, key)
    structure = cfg.get("structure", {})
    protected = set(map(str, structure.get("protected_entity_ids", [])))
    scaling_ids = set(map(str, structure.get("scaling_campaign_ids", [])))
    notes, planned, skipped = [], [], []

    writes_ok, scaling_ok = not read_only, True
    if kind == "monitor":
        writes_ok = bool(perms.get("allow_daily_migration"))
        notes.append("Daily monitor: read-only" + (" except authorized eligible migrations." if writes_ok else "."))
    if settings.kill_switch_active(conn, key):
        writes_ok = False
        notes.append("Kill switch active: analysis only, no actions planned.")
    pending = act.unreconciled(conn, key)
    if pending:
        writes_ok = False
        notes.append(f"{len(pending)} dispatched action(s) not yet verified; reconcile platform state before new writes.")
    if kind == "weekly" and scheduled and not in_catch_up_window(now, rules["catch_up_window_hours"]):
        writes_ok = False
        notes.append("Started outside the weekly catch-up window: read-only analysis; launches wait for next window.")
    emergencies = _detect_emergencies(conn, key, snapshot, rules, cfg, now)
    if context is not None and context.emergency:
        scaling_ok = False
    if emergencies:
        scaling_ok = False
        if any(k == "connector_failure" for _, k, _ in emergencies):
            writes_ok = False
            notes.append("Connector failure: all writes for this account stopped this run.")
        notes.append("Emergency conditions detected: scaling and new launches blocked; urgent incident recorded.")

    ads = [mark_quality(dict(a)) for a in snapshot.get("ads", [])]
    by_id = {str(a["ad_id"]): a for a in ads}
    verdicts = {}
    for ad in ads:
        # v2: campaign role comes from the persisted discovery registry, never from names
        ad["managed_role"] = managed_role(conn, key, ad.get("campaign_id"))
        if snapshot.get("tracking_healthy") is False:
            ad["tracking_healthy"] = False
        st = _stored_state(conn, key, str(ad["ad_id"]))
        v = classify(ad, cfg, rules, now, protected, st)
        verdicts[str(ad["ad_id"])] = v
        with tx(conn):
            conn.execute(
                "INSERT INTO ad_state(account_key,ad_id,classification,last_verdict_json,updated_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(account_key,ad_id) DO UPDATE SET classification=excluded.classification, "
                "last_verdict_json=excluded.last_verdict_json, updated_at=excluded.updated_at",
                (key, str(ad["ad_id"]), v.classification.value, json.dumps(v.as_dict()), now.isoformat()))

    def plan(a_type, target, params, reason, delta=0.0):
        if not writes_ok or (kind == "monitor" and params.get("reason_code") != "migration_original"):
            skipped.append({"action_type": a_type, "target_id": target,
                            "reason": "writes disabled this run" if not writes_ok else "daily monitor: recommendation only"})
            return None
        if platform == "tiktok" and "family" not in params:
            lin = lineage(snapshot, target) or {}
            camp = next((c for c in snapshot.get("campaigns", []) if str(c.get("campaign_id")) == str(lin.get("campaign_id") or target)), {})
            fam = lin.get("family") or camp.get("family")
            if fam:  # unknown family stays unset -> the call builder refuses (fail closed)
                params = dict(params, family=fam)
        res = act.plan(conn, key, a_type, target, params, rules, cycle_id, reason, now, delta, context=context)
        planned.append(res)
        return res

    active = lambda a: str(a.get("effective_status") or a.get("status") or "").upper() in ("ACTIVE", "ENABLE")  # noqa: E731
    # ---- Phase 4: pending migrations (stage B) -----------------------------
    migrations = []
    campaign_daily = snapshot.get("campaign_daily") or {}
    for row in conn.execute("SELECT * FROM migration_registry WHERE account_key=? AND status='MIGRATION_PENDING'", (key,)).fetchall():
        oid = row["original_ad_id"]
        orig = by_id.get(oid)
        if not orig:
            notes.append(f"Pending migration {oid}: original ad missing from snapshot; skipped.")
            continue
        copy = by_id.get(str(row["duplicated_ad_id"] or ""))
        dest_camp = str(copy.get("campaign_id")) if copy else None
        res = migration.stage_b(conn, key, cfg, rules, orig, copy, campaign_daily.get(dest_camp or "", []),
                                snapshot.get("account_daily"), snapshot.get("tracking_healthy"), now)
        migrations.append({"ad_id": oid, "duplicated_ad_id": row["duplicated_ad_id"], **res})
        with tx(conn):
            conn.execute("UPDATE migration_registry SET last_evaluation_json=?, updated_at=? WHERE account_key=? AND original_ad_id=?",
                         (json.dumps(res), now.isoformat(), key, oid))
        if res["result"] == "PASS" and active(orig):
            plan("pause_ad", oid, {"reason_code": "migration_original", "ad_set_id": orig.get("ad_set_id"),
                                   "campaign_id": orig.get("campaign_id")}, "all migration conditions passed")
            break  # one migration pause per account per run

    # ---- Phase 5: loss reduction --------------------------------------------
    losers = [i for i, v in verdicts.items() if v.classification == C.CONFIRMED_LOSER and v.pause_allowed
              and active(by_id[i])]
    by_group = {}
    for a in ads:
        by_group.setdefault(str(a.get("ad_set_id")), []).append(a)
    for ad_id in losers:
        ad = by_id[ad_id]
        group = by_group.get(str(ad.get("ad_set_id")), [])
        others_active = [g for g in group if str(g["ad_id"]) != ad_id and active(g) and str(g["ad_id"]) not in losers]
        v = verdicts[ad_id]
        plan("pause_ad", ad_id, {"reason_code": "performance", "classification": v.classification.value,
                                 "pause_allowed": True, "ad_set_id": ad.get("ad_set_id"), "campaign_id": ad.get("campaign_id"),
                                 "last_active_in_group": not others_active}, "; ".join(v.reasons))

    # ---- Phase 6: winner promotion (stage A) --------------------------------
    campaigns = {str(c["campaign_id"]): c for c in snapshot.get("campaigns", [])}
    scaling_campaign = next((campaigns[c] for c in campaigns if c in scaling_ids), None)
    if scaling_campaign is not None:
        scaling_campaign = dict(scaling_campaign,
                                objective_match=scaling_campaign.get("objective") in (None, cfg["objective"]),
                                destination_ad_set_id=scaling_campaign.get("destination_ad_set_id") or structure.get("destination_ad_set_id"))
    cbo_assets = {str(x) for a in ads if str(a.get("campaign_id")) in scaling_ids
                  for x in (a.get("creative_platform_asset_ids") or [])}
    winners = [i for i, v in verdicts.items() if v.classification in (C.VALIDATED_WINNER, C.SCALING_WINNER)
               and str(by_id[i].get("campaign_id")) not in scaling_ids]
    winners.sort(key=lambda i: (-(verdicts[i].metrics.get("results") or 0), verdicts[i].metrics.get("cost_per_result") or 1e18))
    if winners and scaling_campaign is None:
        need = rules["cbo_creation"]["min_validated_winners"]
        if structure.get("allow_create_cbo") and len(winners) >= need and scaling_ok:
            plan("create_campaign", f"new-cbo-{cfg['objective']}", {"budget_type": "CBO",
                 "name_pattern": "CBO | SCALING | {PRODUCT} | {MARKET}", "winner_ad_ids": winners},
                 f"{len(winners)} validated winners and no compatible CBO scaling campaign")
        else:
            notes.append(f"{len(winners)} validated winner(s) but no compatible CBO scaling campaign; creation "
                         f"{'not allowed by account settings' if not structure.get('allow_create_cbo') else f'needs >= {need} winners and no emergency'}.")
    elif scaling_campaign is not None:
        for ad_id in winners:
            ad = by_id[ad_id]
            res = migration.stage_a(conn, key, cfg, ad, verdicts[ad_id], scaling_campaign, cbo_assets, rules)
            migrations.append({"ad_id": ad_id, **res})
            if res["result"] != "PASS":
                continue
            if not scaling_ok:
                skipped.append({"action_type": "duplicate_ad_to_campaign", "target_id": ad_id, "reason": "emergency"})
                continue
            dest_id, dest_note = _select_destination(ad, scaling_campaign, rules, cfg)
            if dest_id is None:
                if dest_note.get("decision") == "create_group" and scaling_ok:
                    plan("create_ad_set", str(scaling_campaign["campaign_id"]),
                         {"campaign_id": str(scaling_campaign["campaign_id"]), "template_group_id": dest_note.get("template_group_id"),
                          "purpose": "cbo_destination"},
                         "compatible CBO groups are full; new group inside the EXISTING CBO campaign (needs authorization)")
                notes.append(f"Winner {ad_id}: {dest_note.get('reason')}")
                continue
            if platform == "meta":
                plan("duplicate_ad_to_campaign", ad_id, {"destination_ad_set_id": dest_id,
                                                          "campaign_id": ad.get("campaign_id"), "ad_set_id": ad.get("ad_set_id")},
                     "validated winner promotion into CBO scaling")
            else:
                # TikTok has no single-ad copy: recreate the ad in the CBO group
                # (records a migration entry exactly like a duplicate on completion)
                plan("recreate_ad", ad_id, {"destination_ad_group_id": dest_id, "campaign_id": ad.get("campaign_id"),
                                            "ad_set_id": ad.get("ad_set_id"),
                                            "destination_campaign_id": str(scaling_campaign["campaign_id"])},
                     "validated winner recreation into CBO scaling (TikTok has no ad copy tool)")

    # ---- Phase 7: vertical scaling -------------------------------------------
    total = snapshot.get("account_total_daily_budget")
    delta = 0.0
    recently_promoted = any(p and p["action_type"] == "duplicate_ad_to_campaign" for p in planned)
    for c in snapshot.get("campaigns", []):
        cid = str(c["campaign_id"])
        if cid in protected or cid not in scaling_ids or c.get("budget_type") != "CBO" or not c.get("daily_budget"):
            continue
        if not scaling_ok:
            notes.append(f"Campaign {cid}: scaling blocked by emergency conditions."); continue
        if recently_promoted:
            notes.append(f"Campaign {cid}: vertical scaling deferred; new winners promoted this cycle (avoid simultaneous changes).")
            continue
        rows = sorted(campaign_daily.get(cid, []), key=lambda d: d["date"])[-7:]
        try:
            t = aggregate(rows, cfg["objective"])
        except DataQualityError:
            notes.append(f"Campaign {cid}: invalid data, no scaling."); continue
        cpr = safe_div(t.spend, t.results)
        target = cfg["targets"]["target_cost_per_result"]
        t_roas = cfg["targets"].get("target_roas")
        roas_ok = not (cfg["objective"] == "purchase" and t_roas) or (t.roas() or 0) >= t_roas
        if len(rows) >= 7 and t.results >= rules["winner"]["min_conversions"] and cpr is not None and cpr <= target and roas_ok \
                and snapshot.get("tracking_healthy") is not False:
            p = scaling.propose_increase(platform, rules, cfg, float(c["daily_budget"]))
            if p["new_budget"] > p["old_budget"]:
                res = plan("increase_budget", cid, {"level": "campaign", "old_budget": p["old_budget"],
                                                    "new_budget": p["new_budget"], "account_total_daily_budget": total,
                                                    "in_learning": c.get("learning_stage") == "LEARNING", "campaign_id": cid},
                           f"7d cost/result {cpr} <= target {target}", delta)
                if res and res["status"] in ("approved", "planned", "simulated"):
                    delta += p["new_budget"] - p["old_budget"]

    counts = {}
    for v in verdicts.values():
        counts[v.classification.value] = counts.get(v.classification.value, 0) + 1
    summary = {"ads": len(ads), "classifications": counts,
               "actions": {s: sum(1 for p in planned if p["status"] == s) for s in ("simulated", "planned", "approved", "blocked")},
               "duplicates_skipped": sum(1 for p in planned if p.get("duplicate")),
               "writes_enabled": writes_ok, "scaling_enabled": scaling_ok, "incidents": len(emergencies)}
    with tx(conn):
        log_event(conn, "cycle_completed", json.dumps(summary), key)
    return {"summary": summary, "verdicts": [v.as_dict() for v in verdicts.values()], "actions": planned,
            "skipped": skipped, "migrations": migrations, "notes": notes,
            "incidents": [{"severity": s, "kind": k, "detail": d} for s, k, d in emergencies]}
