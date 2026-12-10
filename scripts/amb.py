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
        return out({"python": sys.version.split()[0], "db_integrity": chk, "state_db": str(db.db_path()),
                    "plugin_root": str(ROOT), "rules_version": rules["version"]})
    if args.cmd == "account":
        if args.sub == "add":
            return out({"account_key": accounts.add_account(conn, load_file(args.file)), "mode": "dry_run"})
        if args.sub == "update":
            accounts.update_account(conn, args.key, load_file(args.file)); return out({"updated": args.key})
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
    if args.cmd == "log":
        q, a2 = "SELECT * FROM event_log", []
        if args.account:
            q += " WHERE account_key=?"; a2.append(args.account)
        q += " ORDER BY id DESC LIMIT ?"; a2.append(args.limit)
        return out([dict(r) for r in conn.execute(q, a2)])


if __name__ == "__main__":
    try:
        main()
    except (accounts.AccountError, ValueError, KeyError, PermissionError, locks.LockBusy) as ex:
        from ai_media_buyer.util import redact
        print(json.dumps({"error": type(ex).__name__, "message": redact(str(ex))}))
        sys.exit(2)
