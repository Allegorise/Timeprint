"""Helper tools for Timeprint. Everything works on the local database only.

  python tools.py export [--from 2026-12-01] [--to 2026-12-14] [--format csv|json|both] [--out folder]
  python tools.py fix                      interactive correction of a segment's classification (wizard)
  python tools.py fix --id 12,15-18 --context "Client work" [--tool X] [--kind active] [--note "..."]
  python tools.py fix --id 12 --revert     restores the original classification (also kept in history)
  python tools.py check                    data quality check (overlaps, gaps, daily totals)
  python tools.py titles [--process "grok bot"] [--seconds 60]
                                           prints window titles of a process live (NOTHING is stored)
"""
import argparse
import csv
import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import tracker

KINDS = ("active", "idle", "off", "untracked")
EXPORT_COLS = ["id", "start", "end", "start_utc", "end_utc", "duration_s", "kind", "detail", "tool", "context",
               "variant", "app", "corrected", "orig_kind", "orig_tool", "orig_context", "correction_note",
               "corrected_at", "run_id", "settings_id", "rules_hash", "rules_version", "tracker_version",
               "poll_seconds", "idle_minutes"]


def utc(ts):
    return tracker.parse(ts).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch(db, date_from=None, date_to=None):
    q = """select e.id, e.start_ts, e.end_ts, e.kind, e.detail, e.tool, e.context, e.variant, e.app,
                  e.corrected, e.orig_kind, e.orig_tool, e.orig_context, e.correction_note, e.corrected_ts,
                  e.run_id, e.settings_id, s.rules_hash, s.rules_version, s.tracker_version,
                  s.poll_seconds, s.idle_minutes
           from segments_effective e left join settings s on s.id = e.settings_id
           where e.end_ts > e.start_ts"""
    args = []
    if date_from:
        q += " and e.end_ts > ?"
        args.append(date_from + "T00:00:00")
    if date_to:
        q += " and e.start_ts < ?"
        args.append((datetime.strptime(date_to, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00"))
    rows = []
    for r in db.execute(q + " order by e.start_ts, e.id", args):
        (i, a, b, kind, detail, tool, ctx, variant, app, corr, ok, ot, oc, note, cts, run, sid, rh, rv, tv, poll, idle) = r
        rows.append({"id": i, "start": a, "end": b, "start_utc": utc(a), "end_utc": utc(b),
                     "duration_s": int((tracker.parse(b) - tracker.parse(a)).total_seconds()),
                     "kind": kind, "detail": detail, "tool": tool, "context": ctx, "variant": variant, "app": app,
                     "corrected": int(bool(corr)), "orig_kind": ok, "orig_tool": ot, "orig_context": oc,
                     "correction_note": note, "corrected_at": cts, "run_id": run, "settings_id": sid,
                     "rules_hash": rh, "rules_version": rv, "tracker_version": tv,
                     "poll_seconds": poll, "idle_minutes": idle})
    return rows


SUMMARY_COLS = ["date", "kind", "category", "tool", "context", "conversation", "app", "seconds", "minutes"]
SUMMARY_NAME = "timeprint-latest.csv"


def tool_categories(path=None):
    """{tool: category} from config.json (the category is the group above tools, e.g. Communication)."""
    with open(path or tracker.CONFIG_PATH, encoding="utf-8") as f:
        return {r["tool"]: r["category"] for r in json.load(f).get("tools", []) if r.get("category")}


def name_rules(path=None):
    """The window / chat name rules (`names`) from config.json."""
    with open(path or tracker.CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f).get("names", [])


def daily_summary(db, categories=None, names=None):
    """One row per day x kind x tool x context x conversation x app, with corrections applied.
    `category` comes from the current rules (`categories`: {tool: category}; `names`: the window /
    chat name rules, which win), not from the database.
    `conversation` is the stored variant (chat or bot name) of a classified tool. A segment that crosses midnight is split between the days."""
    total = {}
    for a, b, kind, tool, ctx, variant, app, orig in db.execute(
            "select start_ts, end_ts, kind, tool, context, variant, app, orig_tool from segments_effective where end_ts > start_ts"):
        a, b = tracker.parse(a), tracker.parse(b)
        if "Other" in (tool, orig):
            variant = ""                                  # a website name stored by discovery mode is not a conversation
        while a < b:
            nxt = min(b, datetime.combine(a.date() + timedelta(days=1), datetime.min.time(), a.tzinfo))
            named = tracker.name_rule({"names": names or []}, tool, variant, "category")
            key = (a.strftime("%Y-%m-%d"), kind, named or (categories or {}).get(tool, ""), tool or "", ctx or "",
                   variant or "", app or "")
            total[key] = total.get(key, 0) + int((nxt - a).total_seconds())
            a = nxt
    return [dict(zip(SUMMARY_COLS, k + (s, round(s / 60, 1)))) for k, s in sorted(total.items())]


def write_summary(db, path=None):
    """Writes the daily summary to one file with a fixed name (for a local bot to read). Returns the path."""
    path = path or os.path.join(tracker.BASE, "exports", SUMMARY_NAME)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=SUMMARY_COLS)
        w.writeheader()
        w.writerows(daily_summary(db, tool_categories(), name_rules()))
    os.replace(tmp, path)                                 # atomic: a reader never sees half a file
    return path


def cmd_export(db, a):
    if a.summary:
        print("Summary CSV:", write_summary(db))
        return
    rows = fetch(db, a.date_from, a.date_to)
    out = a.out or os.path.join(tracker.BASE, "exports")
    os.makedirs(out, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = f"activity_{a.date_from or 'start'}_{a.date_to or 'now'}_{stamp}"
    if a.format in ("csv", "both"):
        p = os.path.join(out, name + ".csv")
        with open(p, "w", newline="", encoding="utf-8-sig") as f:   # BOM so Excel reads UTF-8
            w = csv.DictWriter(f, fieldnames=EXPORT_COLS)
            w.writeheader()
            w.writerows(rows)
        print("CSV: ", p)
    if a.format in ("json", "both"):
        def table(sql):
            cur = db.execute(sql)
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, r)) for r in cur]
        settings = table("select * from settings order by id")
        for s in settings:
            s["config"] = json.loads(s.pop("config_json"))
        doc = {"exported_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
               "range": {"from": a.date_from, "to": a.date_to},
               "notes": {"timestamps": "start/end = local computer time; *_utc = the same in UTC",
                         "kind": "active | idle (detail no_input/locked) | off (detail standby/sleep/shutdown) | "
                                 "untracked (detail tracker_not_running/no_samples)",
                         "corrected": "1 = manually corrected; original values are in orig_*",
                         "privacy": "no window titles, keystrokes, content or screenshots"},
               "settings": settings,
               "runs": table("select * from runs order by id"),
               "corrections": table("select * from corrections order by id"),
               "segments": rows}
        p = os.path.join(out, name + ".json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
        print("JSON:", p)
    print(f"{len(rows)} segments.")


def parse_ids(text):
    ids = []
    for part in text.replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-", 1)
            ids.extend(range(int(lo), int(hi) + 1))
        else:
            ids.append(int(part))
    return ids


def apply_fix(db, ids, kind=None, tool=None, context=None, note="", revert=False, variant=None):
    """Writes the correction as a NEW row in corrections. The segments table is never changed."""
    now = tracker.iso(datetime.now())
    done = 0
    for i in ids:
        r = db.execute("select kind, tool, context, orig_kind, orig_tool, orig_context, variant, orig_variant "
                       "from segments_effective where id=?", (i,)).fetchone()
        if not r:
            print(f"  segment {i} does not exist - skipped")
            continue
        new = (r[3], r[4], r[5]) if revert else (kind or r[0], r[1] if tool is None else tool,
                                                 r[2] if context is None else context)
        var = r[7] if revert else (r[6] if variant is None else variant)   # a correction row is the full new state
        if new == (r[0], r[1], r[2]) and var == r[6]:
            continue
        db.execute("insert into corrections(segment_id,corrected_ts,kind,tool,context,note,variant) values(?,?,?,?,?,?,?)",
                   (i, now, *new, note or ("revert" if revert else ""), var))
        done += 1
    db.commit()
    return done


def show_day(db, day, min_seconds=60):
    rows = [r for r in fetch(db, day, day) if r["duration_s"] >= min_seconds]
    print(f"\n{'ID':>6}  {'from':8} {'to':8} {'duration':>9}  state      tool         context")
    for r in rows:
        m = r["duration_s"] // 60
        mark = " *" if r["corrected"] else ""
        tool = r["tool"] + ("/" + r["variant"] if r["variant"] else "")
        print(f"{r['id']:>6}  {r['start'][11:]} {r['end'][11:]} {m:>5} min  {r['kind']:<10} {tool:<12} {r['context']}{mark}")
    print("(* = already corrected manually; segments shorter than 1 min are hidden)")


def cmd_fix(db, a):
    if a.id:
        ids = parse_ids(a.id)
        if not (a.revert or a.kind or a.tool is not None or a.context is not None or a.variant is not None):
            sys.exit("Give at least one of --tool / --context / --kind / --variant, or --revert.")
        print(f"Segments corrected: {apply_fix(db, ids, a.kind, a.tool, a.context, a.note or '', a.revert, a.variant)}")
        return
    day = input(f"Day (YYYY-MM-DD, Enter = today {datetime.now():%Y-%m-%d}): ").strip() or f"{datetime.now():%Y-%m-%d}"
    show_day(db, day)
    ids = parse_ids(input("\nSegment IDs to correct (e.g. 12,15-18; Enter = quit): "))
    if not ids:
        return
    tool = input("New tool (Enter = unchanged): ").strip() or None
    context = input("New context (Enter = unchanged): ").strip() or None
    kind = input("New state active/idle (Enter = unchanged): ").strip() or None
    if kind and kind not in KINDS:
        sys.exit(f"Unknown state '{kind}'.")
    note = input("Note (why): ").strip()
    print(f"Segments corrected: {apply_fix(db, ids, kind, tool, context, note)}  (original values are kept)")


def audit(db):
    """Returns (problems, per-day summary). A problem = an overlap, a gap or an unsplit midnight."""
    rows = db.execute("select id,start_ts,end_ts,kind from segments where end_ts>start_ts order by start_ts,id").fetchall()
    problems, days, prev_end, prev_id = [], {}, None, None
    for i, a, b, kind in rows:
        if prev_end and a < prev_end:
            problems.append(f"OVERLAP: segment {i} starts {a}, but segment {prev_id} ends only at {prev_end}")
        elif prev_end and a > prev_end:
            problems.append(f"GAP: {prev_end} -> {a} (between segments {prev_id} and {i}) is not assigned to any state")
        if a[:10] != (tracker.parse(b) - timedelta(seconds=1)).strftime("%Y-%m-%d"):
            problems.append(f"MIDNIGHT: segment {i} ({a} -> {b}) is not split")
        d = days.setdefault(a[:10], dict.fromkeys(KINDS, 0))
        d[kind] = d.get(kind, 0) + (tracker.parse(b) - tracker.parse(a)).total_seconds()
        if not prev_end or b > prev_end:
            prev_end, prev_id = b, i
    for day, d in days.items():
        if sum(d.values()) > 86400:
            problems.append(f"DAY {day}: total {sum(d.values()) / 3600:.2f} h exceeds 24 h")
    return problems, days


def cmd_check(db, a):
    problems, days = audit(db)
    print(f"{'day':10}  {'active':>8} {'idle':>8} {'PC off':>8} {'untracked':>9} {'total':>8}")
    for day, d in sorted(days.items()):
        h = lambda s: f"{s / 3600:.2f} h"
        print(f"{day}  {h(d['active']):>8} {h(d['idle']):>8} {h(d['off']):>8} {h(d['untracked']):>9} {h(sum(d.values())):>8}")
    runs = db.execute("select count(*), min(started_ts), max(last_tick_ts) from runs").fetchone()
    print(f"\nTracker runs: {runs[0]} (first start {runs[1]}, last heartbeat {runs[2]})")
    for r in db.execute("select id, first_seen_ts, rules_hash, rules_version, tracker_version, poll_seconds, idle_minutes "
                        "from settings order by id"):
        print(f"Rules #{r[0]} since {r[1]}: hash {r[2]}, version '{r[3]}', tracker {r[4]}, sample {r[5]} s, idle {r[6]} min")
    print(f"Manual corrections: {db.execute('select count(*) from corrections').fetchone()[0]}")
    if problems:
        print(f"\nPROBLEMS ({len(problems)}):")
        for p in problems[:50]:
            print("  " + p)
        sys.exit(1)
    print("\nOK - no overlaps and no unassigned gaps; every second is counted exactly once.")


def cmd_titles(db, a):
    """Live print of a process's window titles. Only to check what can be told apart; stores nothing."""
    u = tracker.user32
    seen = set()
    proto = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def scan():
        found = set()

        def cb(h, _):
            if not u.IsWindowVisible(h):
                return True
            pid = wt.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if a.process.lower() in tracker.process_name(pid.value):
                buf = ctypes.create_unicode_buffer(512)
                u.GetWindowTextW(h, buf, 512)
                if buf.value:
                    found.add(buf.value)
            return True
        u.EnumWindows(proto(cb), 0)
        return found

    print(f"Watching window titles of process '{a.process}' for {a.seconds} s...")
    end = time.time() + a.seconds
    while time.time() < end:
        for t in scan() - seen:
            seen.add(t)
            print(f"  {datetime.now():%H:%M:%S}  new title: {t!r}")
        time.sleep(1)
    print(f"Done. Distinct titles: {len(seen)}. Nothing was stored.")


def main():
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    tracker.ensure_config()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("--from", dest="date_from")
    e.add_argument("--to", dest="date_to")
    e.add_argument("--format", choices=["csv", "json", "both"], default="both")
    e.add_argument("--out")
    e.add_argument("--summary", action="store_true", help="only rewrite exports/" + SUMMARY_NAME)
    f =sub.add_parser("fix")
    f.add_argument("--id")
    f.add_argument("--tool")
    f.add_argument("--context")
    f.add_argument("--variant", help="bot or conversation name")
    f.add_argument("--kind", choices=KINDS)
    f.add_argument("--note")
    f.add_argument("--revert", action="store_true")
    sub.add_parser("check")
    t = sub.add_parser("titles")
    t.add_argument("--process", default="grok bot")
    t.add_argument("--seconds", type=int, default=60)
    a = ap.parse_args()
    db = tracker.open_db()
    {"export": cmd_export, "fix": cmd_fix, "check": cmd_check, "titles": cmd_titles}[a.cmd](db, a)


if __name__ == "__main__":
    main()
