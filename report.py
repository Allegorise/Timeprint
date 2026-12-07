"""Generates report.html (daily statistics + timeline) and opens it in the browser.

    python report.py              last 92 days, opens the browser
    python report.py --days 14    different range
    python report.py --no-open    only writes the file

The same page is served live by the tracker (tray icon -> Open report); only there can
websites be assigned to categories, because a static file cannot save anything.
"""
import argparse
import json
import os
import webbrowser
from datetime import datetime, timedelta

import tools
import tracker

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "activity.db")
CONFIG_PATH = os.path.join(BASE, "config.json")
OUT_PATH = os.path.join(BASE, "report.html")
TEMPLATE_PATH = os.path.join(BASE, "report_template.html")
KEEP = ("id", "start", "end", "kind", "detail", "tool", "context", "variant", "app",
        "corrected", "orig_kind", "orig_tool", "orig_context", "correction_note")


def build(days=92, api_token=None):
    """Returns (html, segment count). The html is one self-contained page. api_token is set only
    when the page is served by the tracker's local web UI; it enables the controls that save."""
    tracker.ensure_config()
    with open(CONFIG_PATH, encoding="utf-8") as f:
        cfg = json.load(f)
    since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    db = tracker.open_db(DB_PATH)
    try:
        rows = [{k: r[k] for k in KEEP} for r in tools.fetch(db, since)]
    finally:
        db.close()
    data = {
        "generated": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "days": days,
        "tools": [r["tool"] for r in cfg.get("tools", [])],
        "contexts": [r["context"] for r in cfg.get("contexts", [])],
        "defaultContext": cfg.get("default_context", "Unassigned"),
        "toolContext": {t: r["context"] for r in cfg.get("contexts", []) for t in r.get("tool", [])},
        "rules": [{"tool": r["tool"], "process": r.get("process", []), "domain": r.get("domain", [])}
                  for r in cfg.get("tools", [])],
        "ctxRules": [{"context": r["context"], "process": r.get("process", []), "domain": r.get("domain", [])}
                     for r in cfg.get("contexts", [])],
        "browsers": cfg.get("browsers", []),
        "toolCategory": {r["tool"]: r["category"] for r in cfg.get("tools", []) if r.get("category")},
        "discovery": bool(cfg.get("discover_domains")),
        "aiTools": [r["tool"] for r in cfg.get("tools", []) if tracker.is_ai_tool(cfg, r)],
        "aiCategories": sorted({c for c in [r.get("category") for r in cfg.get("tools", [])]
                                + [r.get("category") for r in cfg.get("names", [])] if tracker.is_ai_category(cfg, c)}),
        "titleTools": [r["tool"] for r in cfg.get("tools", [])
                       if r.get("record_names") is not False
                       and (r.get("variant_from_title") or r.get("variant_from_ui_title") or r.get("record_names"))],
        "recordNames": {r["tool"]: tracker.records_names(r) for r in cfg.get("tools", [])},
        "names": [{k: r.get(k, "") for k in ("tool", "match", "name", "category", "context")} for r in cfg.get("names", [])],
        "api": api_token,
        "segments": rows,
    }
    with open(TEMPLATE_PATH, encoding="utf-8") as f:
        html = f.read()
    return html.replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/")), len(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=92)
    ap.add_argument("--no-open", action="store_true")
    args = ap.parse_args()
    html, n = build(args.days)
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Done: {OUT_PATH}  ({n} segments)")
    if not args.no_open:
        webbrowser.open("file:///" + OUT_PATH.replace("\\", "/"))


if __name__ == "__main__":
    main()
