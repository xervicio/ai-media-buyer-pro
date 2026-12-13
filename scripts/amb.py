#!/usr/bin/env python3
"""amb - AI Media Buyer Pro deterministic engine CLI.

All output is JSON (or Markdown for reports) so Claude can parse it.
State lives in $AMB_HOME or ~/.ai-media-buyer-pro (never inside the plugin).
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ai_media_buyer import __version__  # noqa: E402
from ai_media_buyer.adapters import capabilities  # noqa: E402
from ai_media_buyer.adapters.calls import build_call  # noqa: E402
from ai_media_buyer.analytics import eligibility  # noqa: E402
from ai_media_buyer.campaign_management import accounts, actions  # noqa: E402
from ai_media_buyer.creative_registry import registry  # noqa: E402
from ai_media_buyer.decision_engine.cycle import run_cycle  # noqa: E402
from ai_media_buyer.reporting import report  # noqa: E402
from ai_media_buyer.risk_management import locks  # noqa: E402
from ai_media_buyer.scheduling import schedule  # noqa: E402
from ai_media_buyer.storage import db, settings  # noqa: E402
from ai_media_buyer.validation.schema import load_rules, validate_account_config  # noqa: E402
from ai_media_buyer.adapters import runtime_caps  # noqa: E402
from ai_media_buyer.creative_registry import drive_link, media  # noqa: E402
from ai_media_buyer.discovery import accounts as disc_accounts  # noqa: E402
from ai_media_buyer.discovery import campaigns as disc_campaigns  # noqa: E402
from ai_media_buyer.risk_management import budget  # noqa: E402
from ai_media_buyer.runtime import autonomy, run as runmod  # noqa: E402
from ai_media_buyer.runtime import context as ctxmod  # noqa: E402
from ai_media_buyer.scheduling import heartbeat  # noqa: E402
from ai_media_buyer.util import tz_database_available  # noqa: E402


def out(obj):
    print(json.dumps(obj, indent=2, default=str))


def load_file(path):
    return json.loads(Path(path).read_text())


def main(argv=None):
    p = argparse.ArgumentParser(prog="amb", description=__doc__)
    p.add_argument("--now", help="override current time (ISO8601, testing only)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status")
    sub.add_parser("doctor")
    sub.add_parser("version")

    a = sub.add_parser("account")
    asub = a.add_subparsers(dest="sub", required=True)
    x = asub.add_parser("add"); x.add_argument("file")
    x = asub.add_parser("update"); x.add_argument("key"); x.add_argument("file")
    x = asub.add_parser("validate"); x.add_argument("file")
    asub.add_parser("list")
    for n in ("show", "suspend", "resume"):
        x = asub.add_parser(n); x.add_argument("key")

    x = sub.add_parser("mode"); x.add_argument("key"); x.add_argument("mode", nargs="?")
    x = sub.add_parser("permissions"); x.add_argument("op", choices=["set", "show"]); x.add_argument("key"); x.add_argument("file", nargs="?")
    x = sub.add_parser("kill-switch"); x.add_argument("state", choices=["on", "off", "status"]); x.add_argument("--account")

    c = sub.add_parser("cycle")
    c.add_argument("key"); c.add_argument("--snapshot", required=True)
    c.add_argument("--kind", default="weekly", choices=["weekly", "monitor", "audit", "testing", "scaling", "migration"])
    c.add_argument("--read-only", action="store_true"); c.add_argument("--cycle-id")
    c.add_argument("--scheduled", action="store_true", help="started by a scheduled task (enforces catch-up window)")

    ac = sub.add_parser("action")
    acs = ac.add_subparsers(dest="sub", required=True)
    x = acs.add_parser("list"); x.add_argument("--account"); x.add_argument("--status")
    x = acs.add_parser("approve"); x.add_argument("action_id"); x.add_argument("--by", default="user")
    x = acs.add_parser("call"); x.add_argument("action_id")
    x = acs.add_parser("complete"); x.add_argument("action_id")
    g = x.add_mutually_exclusive_group(required=True); g.add_argument("--success", action="store_true"); g.add_argument("--failed", action="store_true")
    x.add_argument("--result", default="{}")
    x = acs.add_parser("plan"); x.add_argument("key"); x.add_argument("action_type"); x.add_argument("target_id")
    x.add_argument("--params", default="{}"); x.add_argument("--cycle-id", default="manual"); x.add_argument("--reason", default="")

    cr = sub.add_parser("creative")
    crs = cr.add_subparsers(dest="sub", required=True)
    for n in ("check", "register"):
        x = crs.add_parser(n); x.add_argument("key"); x.add_argument("--drive-file-id"); x.add_argument("--drive-folder-id", required=True)
        x.add_argument("--sha256"); x.add_argument("--file", help="local file to hash"); x.add_argument("--name", default="")
        x.add_argument("--platform-asset-id", action="append", default=[]); x.add_argument("--phash")
    x = crs.add_parser("eligible"); x.add_argument("key"); x.add_argument("creative_uid")
    x = crs.add_parser("mark"); x.add_argument("key"); x.add_argument("creative_uid"); x.add_argument("status"); x.add_argument("--classification")
    x = crs.add_parser("list"); x.add_argument("key")

    x = sub.add_parser("eligibility"); x.add_argument("--timestamps", required=True, help="JSON object")

    x = sub.add_parser("backup"); x.add_argument("--dest")
    x = sub.add_parser("restore"); x.add_argument("file")
    x = sub.add_parser("schedule"); x.add_argument("op", choices=["show", "next"])
    sub.add_parser("capabilities")
    x = sub.add_parser("lock"); x.add_argument("op", choices=["status", "clear"]); x.add_argument("key")
    x = sub.add_parser("log"); x.add_argument("--account"); x.add_argument("--limit", type=int, default=50)

    # ---- v2 -------------------------------------------------------------
    d = sub.add_parser("discover"); ds = d.add_subparsers(dest="sub", required=True)
    x = ds.add_parser("accounts"); x.add_argument("platform", choices=["meta", "tiktok"]); x.add_argument("--raw", required=True, help="JSON file with the connector's account list response")
    x.add_argument("--info", help="TikTok advertiser_info_get response (optional)")
    x = ds.add_parser("list-accounts"); x.add_argument("--platform")
    x = ds.add_parser("select-account"); x.add_argument("answer"); x.add_argument("--platform")
    x = ds.add_parser("campaigns"); x.add_argument("key"); x.add_argument("--raw", required=True, help="JSON file: list of campaigns with ad sets/groups")
    x = ds.add_parser("proposal"); x.add_argument("key")
    x = ds.add_parser("confirm"); x.add_argument("key"); x.add_argument("--selections", default="{}"); x.add_argument("--by", default="user")

    x = sub.add_parser("verify-drive"); x.add_argument("link"); x.add_argument("--metadata", help="JSON file with Drive files.get metadata for the folder")
    x.add_argument("--account", help="account key: also checks the folder is not used by another account")
    x = sub.add_parser("verify-media"); x.add_argument("file"); x.add_argument("--mime"); x.add_argument("--md5")

    vc = sub.add_parser("caps"); vcs = vc.add_subparsers(dest="sub", required=True)
    x = vcs.add_parser("ingest"); x.add_argument("platform"); x.add_argument("--account-id"); x.add_argument("--tools", required=True, help="JSON file {tool_name: input_schema|null}")
    x = vcs.add_parser("list"); x.add_argument("--scope")
    x = vcs.add_parser("revalidate"); x.add_argument("scope"); x.add_argument("operation"); x.add_argument("--schema", required=True)

    au = sub.add_parser("autonomy"); aus = au.add_subparsers(dest="sub", required=True)
    x = aus.add_parser("grant"); x.add_argument("key"); x.add_argument("--ops", required=True, help="comma-separated operations"); x.add_argument("--by", required=True); x.add_argument("--note", default="")
    x = aus.add_parser("show"); x.add_argument("key")
    x = aus.add_parser("revoke"); x.add_argument("key"); x.add_argument("--reason", default="revoked by user")
    aus.add_parser("operations")

    r = sub.add_parser("run"); rs = r.add_subparsers(dest="sub", required=True)
    x = rs.add_parser("start"); x.add_argument("key"); x.add_argument("workflow"); x.add_argument("--origin", default="manual", choices=["manual", "scheduled"])
    x.add_argument("--dry-run", action="store_true"); x.add_argument("--emergency", action="store_true")
    x = rs.add_parser("stage"); x.add_argument("run_id"); x.add_argument("stage")
    x = rs.add_parser("finish"); x.add_argument("run_id"); x.add_argument("--status", default="finished", choices=["finished", "failed", "aborted"])
    x = rs.add_parser("show"); x.add_argument("run_id")
    x = rs.add_parser("cycle"); x.add_argument("run_id"); x.add_argument("--snapshot", required=True)

    x = acs.add_parser("specify"); x.add_argument("action_id"); x.add_argument("--input", required=True, help="JSON file with the full proposed tool input")
    x = acs.add_parser("reconcile"); x.add_argument("action_id"); x.add_argument("--applied", choices=["yes", "no"], required=True); x.add_argument("--observed", default="{}")
    x = acs.add_parser("pending"); x.add_argument("key")

    x = crs.add_parser("transition"); x.add_argument("key"); x.add_argument("creative_uid"); x.add_argument("to_state")
    for f in ("run-id", "detail", "platform-asset-id", "draft-ad-id", "published-ad-id", "error"):
        x.add_argument(f"--{f}")
    x.add_argument("--publication-verified", action="store_true"); x.add_argument("--delivery-confirmed", action="store_true")
    x.add_argument("--human-release", action="store_true")
    x = crs.add_parser("history"); x.add_argument("key")
    x = crs.add_parser("retry-pending"); x.add_argument("key")
    x = crs.add_parser("import-history"); x.add_argument("key"); x.add_argument("--file", required=True)

    x = sub.add_parser("migration-status"); x.add_argument("key")
    x = sub.add_parser("budget-status"); x.add_argument("key")
    x = sub.add_parser("schedule-status"); x.add_argument("--account")
    x = sub.add_parser("schedule-beat"); x.add_argument("workflow"); x.add_argument("status"); x.add_argument("--account"); x.add_argument("--run-id")

    args = p.parse_args(argv)
    now = datetime.fromisoformat(args.now) if args.now else datetime.now(timezone.utc)
    if args.cmd == "version":
        return out({"version": __version__})
    if args.cmd == "restore":
        return out({"restored_to": str(db.restore(args.file))})
    conn = db.connect()
    rules = load_rules()

    if args.cmd == "status":
        accts = accounts.list_accounts(conn)
        for acc in accts:
            acc["mode"] = settings.account_mode(conn, acc["account_key"])
            acc["kill_switch"] = settings.kill_switch_active(conn, acc["account_key"])
            acc["unreconciled_actions"] = len(actions.unreconciled(conn, acc["account_key"]))
        return out({"version": __version__, "state_db": str(db.db_path()), "global_kill_switch": settings.kill_switch_active(conn),
                    "accounts": accts, "schema": [dict(r) for r in conn.execute("SELECT * FROM schema_migrations")]})
    if args.cmd == "doctor":
        chk = conn.execute("PRAGMA integrity_check").fetchone()[0]
        problems = []
        if sys.version_info < (3, 10):
            problems.append("Python 3.10+ required")
        if not tz_database_available():
            problems.append("IANA timezone database missing (Windows: pip install tzdata); built-in Asia/Manila/UTC fallback in use")
        if chk != "ok":
            problems.append(f"database integrity: {chk}")
        caps = runtime_caps.listing(conn)
        if not caps:
            problems.append("connector capabilities never verified (run verify-connectors)")
        schema_changed = [c for c in caps if c["state"] == runtime_caps.SCHEMA_CHANGED]
        if schema_changed:
            problems.append(f"{len(schema_changed)} operation(s) disabled by connector schema change")
        return out({"version": __version__, "python": sys.version.split()[0], "platform": sys.platform,
                    "db_integrity": chk, "state_db": str(db.db_path()), "plugin_root": str(ROOT),
                    "rules_version": rules["version"], "tz_database": tz_database_available(),
                    "migrations": [dict(r) for r in conn.execute("SELECT * FROM schema_migrations")],
                    "locks": [dict(r) for r in conn.execute("SELECT lock_key, expires_at, stage, run_id FROM locks")],
                    "schedules": heartbeat.status(conn, None, now),
                    "problems": problems, "healthy": not problems})
    if args.cmd == "account":
        if args.sub == "add":
            return out({"account_key": accounts.add_account(conn, load_file(args.file)), "mode": "dry_run"})
        if args.sub == "update":
            return out({"updated": args.key, **(accounts.update_account(conn, args.key, load_file(args.file)) or {})})
        if args.sub == "validate":
            errs = validate_account_config(load_file(args.file)); return out({"valid": not errs, "errors": errs})
        if args.sub == "list":
            return out(accounts.list_accounts(conn))
        if args.sub == "show":
            acc = accounts.get_account(conn, args.key)
            acc["mode"] = settings.account_mode(conn, args.key)
            return out(acc)
        accounts.set_status(conn, args.key, "suspended" if args.sub == "suspend" else "active")
        return out({args.key: args.sub})
    if args.cmd == "mode":
        accounts.get_account(conn, args.key)
        if args.mode:
            settings.set_account_mode(conn, args.key, args.mode)
        return out({args.key: settings.account_mode(conn, args.key)})
    if args.cmd == "permissions":
        accounts.get_account(conn, args.key)
        if args.op == "set":
            perms = load_file(args.file)
            settings.set_(conn, "permissions", json.dumps(perms), args.key)
        return out(json.loads(settings.get(conn, "permissions", args.key, "{}")))
    if args.cmd == "kill-switch":
        scope = args.account or settings.GLOBAL
        if args.state != "status":
            settings.set_(conn, "kill_switch", args.state, scope)
        return out({"scope": scope, "kill_switch": settings.get(conn, "kill_switch", scope, "off")})
    if args.cmd == "cycle":
        snap = load_file(args.snapshot)
        res = run_cycle(conn, args.key, snap, args.kind, now, args.cycle_id, args.read_only, args.scheduled)
        acc = accounts.get_account(conn, args.key)
        text = report.render(res, acc["display_name"], now)
        path = report.save(text, args.key, args.kind, now)
        res["report_path"] = str(path)
        return out(res)
    if args.cmd == "action":
        if args.sub == "list":
            return out(actions.list_actions(conn, args.account, args.status))
        if args.sub == "approve":
            return out(actions.approve(conn, args.action_id, args.by, rules, now))
        if args.sub == "complete":
            return out(actions.complete(conn, args.action_id, args.success, json.loads(args.result), now))
        if args.sub == "plan":
            return out(actions.plan(conn, args.key, args.action_type, args.target_id, json.loads(args.params), rules,
                                    args.cycle_id, args.reason, now))
        if args.sub == "specify":
            return out(actions.specify(conn, args.action_id, load_file(args.input), rules, now))
        if args.sub == "reconcile":
            return out(actions.reconcile(conn, args.action_id, args.applied == "yes", json.loads(args.observed), now))
        if args.sub == "pending":
            return out(actions.unreconciled(conn, args.key))
        if args.sub == "call":
            row = conn.execute("SELECT * FROM actions WHERE action_id=?", (args.action_id,)).fetchone()
            if not row:
                raise SystemExit("unknown action")
            acc = accounts.get_account(conn, row["account_key"])
            call = build_call(acc["platform"], acc["config"], row["action_type"], row["target_id"], json.loads(row["params_json"]))
            return out({"status": row["status"], **call})
    if args.cmd == "creative":
        acc = accounts.get_account(conn, args.key)
        if args.sub in ("check", "register"):
            sha = args.sha256 or (registry.file_sha256(args.file) if args.file else None)
            kw = dict(drive_file_id=args.drive_file_id, drive_folder_id=args.drive_folder_id, sha256=sha,
                      platform_asset_ids=args.platform_asset_id, phash=args.phash,
                      phash_threshold=rules["dedup"]["phash_quarantine_hamming"])
            if args.sub == "check":
                return out(registry.check(conn, args.key, acc["config"], **kw).as_dict())
            if not (args.drive_file_id and sha):
                raise SystemExit("register needs --drive-file-id and --sha256/--file")
            return out(registry.register(conn, args.key, acc["config"], file_name=args.name, **kw).as_dict())
        if args.sub == "eligible":
            ok, why = registry.eligible_for_testing(conn, args.key, args.creative_uid)
            return out({"eligible": ok, "reason": why})
        if args.sub == "mark":
            registry.mark(conn, args.key, args.creative_uid, args.status, args.classification); return out({"ok": True})
        if args.sub == "transition":
            return out(registry.transition(conn, args.key, args.creative_uid, args.to_state, run_id=args.run_id,
                                           detail=args.detail or "", platform_asset_id=args.platform_asset_id,
                                           draft_ad_id=args.draft_ad_id, published_ad_id=args.published_ad_id,
                                           publication_verified=args.publication_verified,
                                           delivery_confirmed=args.delivery_confirmed, human_release=args.human_release,
                                           error=args.error))
        if args.sub == "history":
            return out(registry.history(conn, args.key))
        if args.sub == "retry-pending":
            return out(registry.retry_pending(conn, args.key))
        if args.sub == "import-history":
            return out(registry.import_history(conn, args.key, load_file(args.file)))
        if args.sub == "list":
            return out([dict(r) for r in conn.execute("SELECT creative_uid,drive_file_id,status,classification,first_tested_at,flags "
                                                      "FROM creatives WHERE account_key=?", (args.key,))])
    if args.cmd == "eligibility":
        return out(eligibility.compute(json.loads(args.timestamps), now, rules["observation_hours"]).as_dict())
    if args.cmd == "backup":
        return out({"backup": str(db.backup(conn, args.dest))})
    if args.cmd == "schedule":
        if args.op == "show":
            return out({n: {**s, "utc_cron": schedule.utc_cron(n)} for n, s in schedule.SCHEDULES.items()})
        return out({n: schedule.next_run(n, now).isoformat() for n in schedule.SCHEDULES})
    if args.cmd == "capabilities":
        return out({"capabilities": capabilities.CAPABILITIES, "limitations": capabilities.LIMITATIONS})
    if args.cmd == "lock":
        if args.op == "clear":
            h = locks.holder(conn, args.key)
            if h:
                locks.release(conn, args.key, h["owner"])
        return out({"lock": locks.holder(conn, args.key)})
    if args.cmd == "discover":
        if args.sub == "accounts":
            raw = load_file(args.raw)
            recs = (disc_accounts.normalize_meta(raw) if args.platform == "meta"
                    else disc_accounts.normalize_tiktok(raw, load_file(args.info) if args.info else None))
            disc_accounts.persist(conn, recs)
            rows = disc_accounts.listing(conn, args.platform)
            return out({"count": len(rows), "accounts": rows, "choices": disc_accounts.render_choices(rows)})
        if args.sub == "list-accounts":
            rows = disc_accounts.listing(conn, args.platform)
            return out({"accounts": rows, "choices": disc_accounts.render_choices(rows)})
        if args.sub == "select-account":
            try:
                return out({"selected": disc_accounts.select(conn, args.answer, args.platform)})
            except disc_accounts.SelectionError as ex:
                return out({"ambiguous": True, "message": str(ex), "candidates": ex.candidates,
                            "choices": disc_accounts.render_choices(ex.candidates)})
        acc = accounts.get_account(conn, args.key)
        if args.sub == "campaigns":
            res = disc_campaigns.discover(conn, args.key, acc["config"], load_file(args.raw), now, acc["platform"])
            prop = disc_campaigns.proposal(conn, args.key)
            return out({**res, "proposal": prop, "choices": disc_campaigns.render_choices(prop)})
        if args.sub == "proposal":
            prop = disc_campaigns.proposal(conn, args.key)
            return out({"proposal": prop, "choices": disc_campaigns.render_choices(prop)})
        if args.sub == "confirm":
            return out(disc_campaigns.confirm(conn, args.key, json.loads(args.selections), args.by))
    if args.cmd == "verify-drive":
        try:
            ref = drive_link.parse_folder_link(args.link)
        except drive_link.DriveLinkError as ex:
            return out({"ok": False, "stage": "parse", "error": str(ex)})
        res = {"ok": True, "folder_id": ref.folder_id, "has_resource_key": bool(ref.resource_key), "source": ref.source,
               "note": "resource key is stored only in local state, never in the repository"}
        # isolation: a folder may belong to exactly one account
        for other in accounts.list_accounts(conn):
            ocfg = accounts.get_account(conn, other["account_key"])["config"]
            src = ocfg.get("creative_source", {})
            ids = {src.get("drive_folder_id"), *src.get("allowed_subfolder_ids", [])}
            if ref.folder_id in ids and other["account_key"] != args.account:
                res.update(ok=False, conflict=f"folder already assigned to account {other['account_key']}")
        if args.metadata:
            v = drive_link.verify_folder_metadata(load_file(args.metadata), ref.folder_id)
            res["metadata_check"] = v
            res["ok"] = res["ok"] and v["ok"]
        else:
            res["next_step"] = ("fetch folder metadata with the Google Drive connector (search_files with the folder id, "
                                "or the Drive API adapter) and re-run with --metadata")
        return out(res)
    if args.cmd == "verify-media":
        return out(media.inspect_file(args.file, args.mime, args.md5).as_dict())
    if args.cmd == "caps":
        if args.sub == "ingest":
            return out(runtime_caps.ingest_tool_list(conn, args.platform, args.account_id, load_file(args.tools)))
        if args.sub == "list":
            return out(runtime_caps.listing(conn, args.scope))
        if args.sub == "revalidate":
            return out(runtime_caps.revalidate(conn, args.scope, args.operation, load_file(args.schema)))
    if args.cmd == "autonomy":
        if args.sub == "operations":
            return out({"grantable": sorted(autonomy.GRANTABLE), "never_grantable": sorted(autonomy.NEVER_GRANTABLE)})
        if args.sub == "grant":
            return out(autonomy.grant(conn, args.key, [o.strip() for o in args.ops.split(",") if o.strip()], args.by, note=args.note))
        if args.sub == "show":
            return out({"grant": autonomy.active_grant(conn, args.key)})
        if args.sub == "revoke":
            return out({"revoked": autonomy.revoke(conn, args.key, args.reason)})
    if args.cmd == "run":
        if args.sub == "start":
            return out(runmod.start(conn, args.key, args.workflow, args.origin, args.dry_run, args.emergency,
                                    rules["locks"]["ttl_minutes"], now))
        if args.sub == "stage":
            return out(runmod.stage(conn, args.run_id, args.stage, rules["locks"]["ttl_minutes"], now))
        if args.sub == "finish":
            return out(runmod.finish(conn, args.run_id, args.status, now))
        if args.sub == "show":
            return out(ctxmod.load(conn, args.run_id).as_dict())
        if args.sub == "cycle":
            ctx = ctxmod.load(conn, args.run_id)
            res = run_cycle(conn, ctx.account_key, load_file(args.snapshot), ctx.workflow if ctx.workflow in (
                "weekly", "monitor", "audit", "testing", "scaling", "migration") else "weekly", now, context=ctx)
            acc = accounts.get_account(conn, ctx.account_key)
            text = report.render(res, acc["display_name"], now)
            res["report_path"] = str(report.save(text, ctx.account_key, ctx.workflow, now))
            return out(res)
    if args.cmd == "migration-status":
        return out([dict(r) for r in conn.execute("SELECT * FROM migration_registry WHERE account_key=?", (args.key,))])
    if args.cmd == "budget-status":
        return out(budget.listing(conn, args.key))
    if args.cmd == "schedule-status":
        return out(heartbeat.status(conn, args.account, now))
    if args.cmd == "schedule-beat":
        heartbeat.beat(conn, args.account, args.workflow, args.status, args.run_id, now)
        return out({"ok": True})
    if args.cmd == "log":
        q, a2 = "SELECT * FROM event_log", []
        if args.account:
            q += " WHERE account_key=?"; a2.append(args.account)
        q += " ORDER BY id DESC LIMIT ?"; a2.append(args.limit)
        return out([dict(r) for r in conn.execute(q, a2)])


if __name__ == "__main__":
    try:
        main()
    except (accounts.AccountError, ValueError, KeyError, PermissionError, locks.LockBusy, locks.LockLost) as ex:
        from ai_media_buyer.util import redact
        print(json.dumps({"error": type(ex).__name__, "message": redact(str(ex))}))
        sys.exit(2)
