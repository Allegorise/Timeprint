"""Simulation tests of the core: time, samples and the Windows log are faked, so sleep, lock,
restart, midnight and a long run can be replayed without waiting.   python tests.py
"""
import os
import random
import sqlite3
import unittest
from datetime import datetime, timedelta

import tools
import tracker

CFG = {"rules_version": "t1", "poll_seconds": 5, "idle_minutes": 5, "log_app_name": True,
       "default_context": "Unassigned", "browsers": ["chrome"], "browser_address_class": "Omnibox",
       "tools": [{"tool": "Claude", "process": ["claude"], "title": ["claude"], "domain": ["claude.ai"]},
                 {"tool": "GitHub", "process": [], "title": [], "domain": ["github.com"]},
                 {"tool": "GrokBot", "process": ["grok bot"], "title": [],
                  "variant_from_ui": "heading", "variant_other": "Other bot",
                  "variants": [{"variant": "Scout", "title": ["scout"]}]}],
       "contexts": [{"context": "Client", "title": ["client"], "process": [], "tool": []},
                    {"context": "My company", "title": [], "process": [], "tool": ["GrokBot"]}],
       "never_idle_processes": ["teams"]}


class Cfg:
    def __init__(self, cfg):
        self.cfg = cfg

    def get(self):
        return self.cfg


class Sim:
    """A simulated computer: holds the time, the window state and the list of power events."""

    def __init__(self, db=None, start=datetime(2026, 12, 1, 9, 0, 0)):
        self.db = db or tracker.open_db(":memory:")
        self.now = start
        self.state = {"proc": "claude", "title": "claude", "idle": 0, "locked": False}
        self.events = []
        self.cfg = Cfg(dict(CFG))
        self.eng = None
        self.boot()

    def boot(self):
        self.eng = tracker.Engine(self.db, self.cfg, lambda: dict(self.state),
                                  lambda a, b: [e for e in self.events if a - timedelta(seconds=2) <= e[0] <= b + timedelta(seconds=2)])
        self.eng.start(self.now)

    def run(self, seconds, idle_grows=False, **state):
        self.state.update(state)
        for _ in range(int(seconds // 5)):
            self.now += timedelta(seconds=5)
            if idle_grows:
                self.state["idle"] += 5
            self.eng.step(self.now)

    def jump(self, seconds):
        self.now += timedelta(seconds=seconds)

    def rows(self):
        return self.db.execute("select start_ts,end_ts,kind,tool,context,detail from segments "
                               "where end_ts>start_ts order by start_ts").fetchall()

    def total(self, kind):
        return sum((tracker.parse(b) - tracker.parse(a)).total_seconds() for a, b, k, *_ in self.rows() if k == kind)


class TrackerTests(unittest.TestCase):
    def assertClean(self, sim, first=None):
        """No overlaps, no gaps, and the sum of all states = elapsed time (nothing is counted twice)."""
        problems, _ = tools.audit(sim.db)
        self.assertEqual(problems, [])
        rows = sim.rows()
        span = (tracker.parse(rows[-1][1]) - tracker.parse(rows[0][0])).total_seconds()
        self.assertEqual(sum(sim.total(k) for k in tools.KINDS), span)
        if first:
            self.assertEqual(rows[0][0], tracker.iso(first))

    def test_idle_is_backdated_to_last_input(self):
        s = Sim()
        s.run(600)                                        # 10 min of work
        s.run(300, idle_grows=True)                       # 5 min without input -> threshold reached
        s.run(300, idle_grows=True)
        self.assertEqual(s.total("active"), 600)          # active time ends at the last input
        self.assertEqual(s.total("idle"), 600)
        self.assertClean(s)

    def test_popup_during_idle_is_not_counted_as_work(self):
        s = Sim()
        s.run(600)
        s.run(120, idle_grows=True)
        s.run(180, idle_grows=True, proc="chrome", title="news")   # the window changed by itself, no input
        s.run(60, idle_grows=True)
        self.assertEqual(s.total("active"), 600)
        self.assertEqual(s.total("idle"), 360)
        self.assertClean(s)

    def test_lock_is_idle_from_lock_moment(self):
        s = Sim()
        s.run(600)
        s.run(900, locked=True, proc="lockapp")
        s.run(300, locked=False, proc="claude", idle=0)
        kinds = [(r[2], r[5]) for r in s.rows()]
        self.assertEqual(kinds, [("active", ""), ("idle", "locked"), ("active", "")])
        self.assertEqual(s.total("idle"), 900)
        self.assertClean(s)

    def test_sleep_while_running_is_off_not_idle(self):
        s = Sim()
        s.run(600)
        t = s.now
        s.events = [(t + timedelta(seconds=20), "off", "standby"), (t + timedelta(hours=2, seconds=-3), "on", "resume")]
        s.jump(7200)                                      # + 5 s until the first sample after wake-up
        s.run(300, idle=7300)                             # after wake-up Windows reports a stale last input
        s.run(300, idle=0)
        rows = s.rows()
        self.assertEqual([(r[2], r[5]) for r in rows][:2], [("active", ""), ("off", "standby")])
        self.assertEqual(s.total("off"), 7205)            # short edges are merged into the sleep
        self.assertEqual(s.total("untracked"), 0)
        self.assertEqual(s.total("active"), 600 + 295)    # the sleep is not back-dated into idle time;
        self.assertEqual(s.total("idle"), 300)            # a state change has a resolution of 1 sample (5 s)
        self.assertClean(s)

    def test_short_sleep_is_detected(self):
        s = Sim()
        s.run(600)
        t = s.now
        s.events = [(t + timedelta(seconds=1), "off", "standby"), (t + timedelta(seconds=19), "on", "resume")]
        s.jump(15)                                         # the next sample comes 20 s later
        s.run(300)
        self.assertEqual(s.total("off"), 20)
        self.assertEqual(s.total("active"), 600 + 295)
        self.assertClean(s)

    def test_freeze_without_power_event_is_untracked(self):
        s = Sim()
        s.run(300)
        s.jump(1800)
        s.run(300)
        self.assertEqual(s.total("untracked"), 1805)
        self.assertEqual(s.rows()[1][5], "no_samples")
        self.assertClean(s)

    def test_shutdown_and_restart_three_distinct_states(self):
        s = Sim()
        s.run(600)
        s.run(300, idle_grows=True)
        s.run(300, idle_grows=True)                       # idle 10 min
        t = s.now
        down, up = t + timedelta(minutes=30), t + timedelta(hours=10)
        s.events = [(down, "off", "shutdown"), (up, "on", "boot")]
        s.jump(10 * 3600 + 20 * 60)                       # tracker killed, PC on for 30 min, then shut down, start +20 min
        s.boot()
        s.run(300, idle=0)
        got = [(r[2], r[5]) for r in s.rows()]
        self.assertIn(("idle", "no_input"), got)
        self.assertIn(("off", "shutdown"), got)
        self.assertIn(("untracked", "tracker_not_running"), got)
        self.assertEqual(s.total("off"), (up - down).total_seconds())
        self.assertEqual(s.total("untracked"), 30 * 60 + 20 * 60)
        self.assertClean(s)

    def test_tracker_killed_pc_on_is_untracked(self):
        s = Sim()
        s.run(600)
        s.jump(3600)
        s.boot()
        s.run(60)
        self.assertEqual(s.total("untracked"), 3600)
        self.assertEqual(s.total("off"), 0)
        self.assertClean(s)

    def test_hibernate_wake_without_sleep_event_in_window(self):
        s = Sim()
        s.run(600)
        s.events = [(s.now + timedelta(hours=8), "on", "resume")]
        s.jump(8 * 3600 + 4)
        s.run(60, idle=0)
        self.assertEqual(s.total("off"), 8 * 3600 + 4 + 5)
        self.assertClean(s)

    def test_midnight_split_active_and_off(self):
        s = Sim(start=datetime(2026, 12, 1, 23, 50, 0))
        s.run(1200)                                       # work across midnight
        rows = s.rows()
        self.assertEqual(rows[0][1], "2026-12-02T00:00:00")
        self.assertEqual(rows[1][0], "2026-12-02T00:00:00")
        t = s.now
        s.events = [(t + timedelta(seconds=5), "off", "sleep"), (t + timedelta(days=2), "on", "resume")]
        s.jump(2 * 86400)
        s.run(60, idle=0)
        offs = [r for r in s.rows() if r[2] == "off"]
        self.assertEqual(len(offs), 3)                    # Dec 2, all of Dec 3, Dec 4
        self.assertEqual(s.total("off"), 2 * 86400 + 5)
        _, days = tools.audit(s.db)
        self.assertEqual(sum(days["2026-12-03"].values()), 86400)
        self.assertClean(s)

    def test_never_idle_call_is_not_rewritten(self):
        s = Sim()
        s.run(1800, idle_grows=True, proc="teams", title="call")     # a 30 min call without input
        s.run(60, idle_grows=True, proc="claude", title="claude")     # the call ended, the window switched by itself
        self.assertEqual(s.total("active"), 1800)
        self.assertEqual(s.total("idle"), 60)
        self.assertClean(s)

    def test_rules_change_starts_new_segment_with_new_settings(self):
        s = Sim()
        s.run(300)
        s.cfg.cfg = dict(CFG, idle_minutes=3, rules_version="t2")
        s.run(300)
        rows = s.db.execute("select settings_id from segments order by id").fetchall()
        self.assertEqual([r[0] for r in rows], [1, 2])
        st = s.db.execute("select rules_version, poll_seconds, idle_minutes, tracker_version from settings order by id").fetchall()
        self.assertEqual(st, [("t1", 5.0, 5.0, tracker.TRACKER_VERSION), ("t2", 5.0, 3.0, tracker.TRACKER_VERSION)])
        self.assertClean(s)

    def test_correction_keeps_original(self):
        s = Sim()
        s.run(300, proc="chrome", title="something")
        sid = s.db.execute("select id from segments").fetchone()[0]
        tools.apply_fix(s.db, [sid], context="Client", note="it was a client call")
        self.assertEqual(s.db.execute("select context from segments").fetchone()[0], "Unassigned")
        self.assertEqual(s.db.execute("select context, orig_context, corrected, correction_note from segments_effective").fetchone(),
                         ("Client", "Unassigned", 1, "it was a client call"))
        s.run(60)                                          # the tracker keeps extending the same segment
        tools.apply_fix(s.db, [sid], revert=True)
        self.assertEqual(s.db.execute("select context, corrected from segments_effective").fetchone(), ("Unassigned", 0))
        tools.apply_fix(s.db, [sid], variant="Scout", note="heading was hidden")     # bot name corrected, original kept
        self.assertEqual(s.db.execute("select variant, orig_variant, context, corrected from segments_effective").fetchone(),
                         ("Scout", "", "Unassigned", 1))
        tools.apply_fix(s.db, [sid], revert=True)
        self.assertEqual(s.db.execute("select variant, corrected from segments_effective").fetchone(), ("", 0))
        self.assertEqual(s.db.execute("select count(*) from corrections").fetchone()[0], 4)   # history is kept

    def test_last_seen_keeps_the_bot_while_the_heading_is_hidden(self):
        seen = tracker.LastSeen()
        self.assertEqual(seen.keep(1, "h", ""), "")                  # nothing read yet
        self.assertEqual(seen.keep(1, "h", "scout"), "scout")
        self.assertEqual(seen.keep(1, "h", ""), "scout")             # heading gone, same window
        self.assertEqual(seen.keep(2, "h", ""), "")                  # another window knows nothing
        self.assertEqual(seen.keep(1, "h", "other bot"), "other bot")

    def test_title_never_stored_and_variant_from_whitelist(self):
        s = Sim()
        asked = []
        s.run(300, proc="grok bot", title="secret conversation about customer xyz",
              ui=lambda aid: asked.append(aid) or "project manager scout · secret subtitle")
        s.run(300, ui=lambda aid: "unknown bot karel")
        s.run(300, ui=lambda aid: "")                      # element not found
        dump = "\n".join(s.db.iterdump()).lower()
        for secret in ("secret", "xyz", "karel", "manager"):
            self.assertNotIn(secret, dump)
        self.assertEqual(set(asked), {"heading"})          # only the element with the ID from the config is read
        self.assertEqual(s.db.execute("select tool, variant, context from segments order by id").fetchall(),
                         [("GrokBot", "Scout", "My company"), ("GrokBot", "Other bot", "My company"), ("GrokBot", "", "My company")])

    def test_conversation_name_only_for_opted_in_tool(self):
        s = Sim()
        s.cfg.cfg = dict(s.cfg.cfg, tools=s.cfg.cfg["tools"] + [
            {"tool": "ChatGPT", "process": [], "title": ["chatgpt"], "domain": ["chatgpt.com"], "variant_from_title": True}])
        tab = lambda raw, address, sec=60: s.run(sec, proc="chrome", title=raw.lower(), raw_title=raw, addr=lambda cls: address)
        tab("Pricing Strategy - ChatGPT - Google Chrome", "chatgpt.com/c/abc-123")
        tab("(2) Pricing Strategy - Google Chrome", "chatgpt.com/c/abc-123")        # same chat, unread counter
        tab("Trip to Rome - Google Chrome", "chatgpt.com/c/def")
        tab("ChatGPT - Google Chrome", "chatgpt.com/")                             # new chat: no name yet
        tab("Secret Plan - ChatGPT - Google Chrome", "")                           # address unknown: title fallback, no name
        tab("My Private Repo - Google Chrome", "github.com/me/x")                  # tool without the option
        self.assertEqual(s.db.execute("select tool, variant from segments order by id").fetchall(),
                         [("ChatGPT", "Pricing Strategy"), ("ChatGPT", "Trip to Rome"), ("ChatGPT", ""), ("GitHub", "")])
        dump = "\n".join(s.db.iterdump()).lower()
        for secret in ("secret plan", "private repo", "abc-123", "google chrome"):
            self.assertNotIn(secret, dump)
        self.assertEqual(tracker.title_label("ChatGPT \u2013 Microsoft\u200b Edge", "ChatGPT"), "")
        self.assertEqual(len(tracker.title_label("x" * 200, "ChatGPT")), 80)

    def test_daily_summary_for_bot(self):
        import csv
        import tempfile
        s = Sim(start=datetime(2026, 12, 1, 23, 58, 0))
        s.db.execute("insert into segments(start_ts,end_ts,kind,tool,context,variant,app) values "
                     "('2026-12-03T10:00:00','2026-12-03T10:10:00','active','ChatGPT','My company','Pricing Strategy','chrome'),"
                     "('2026-12-03T11:00:00','2026-12-03T11:05:00','active','ChatGPT','My company','Pricing Strategy','chrome'),"
                     "('2026-12-03T12:00:00','2026-12-03T12:02:00','active','Other','Unassigned','secret-site.com','chrome')")
        s.run(240)                                                                  # 23:58 -> 00:02, crosses midnight
        rows = tools.daily_summary(s.db)
        self.assertEqual([(r["date"], r["seconds"]) for r in rows if r["tool"] == "Claude"],
                         [("2026-12-01", 120), ("2026-12-02", 120)])
        self.assertEqual([(r["conversation"], r["seconds"], r["minutes"]) for r in rows if r["tool"] == "ChatGPT"],
                         [("Pricing Strategy", 900, 15.0)])
        self.assertEqual([(r["conversation"], r["seconds"]) for r in rows if r["tool"] == "Other"], [("", 120)])
        with tempfile.TemporaryDirectory() as d:
            p = tools.write_summary(s.db, os.path.join(d, "x", tools.SUMMARY_NAME))
            tools.write_summary(s.db, p)                                            # rewriting the same file works
            with open(p, encoding="utf-8-sig", newline="") as f:
                text = f.read()
            self.assertEqual(len(list(csv.DictReader(text.splitlines()))), len(rows))
            self.assertNotIn("secret-site", text)
            self.assertEqual(os.listdir(os.path.dirname(p)), [tools.SUMMARY_NAME])

    def test_conversation_name_from_desktop_app_element(self):
        s = Sim()
        tools = [dict(r, variant_from_ui_title="RootWebArea") if r["tool"] == "Claude" else r for r in s.cfg.cfg["tools"]]
        s.cfg.cfg = dict(s.cfg.cfg, tools=tools)
        asked = []
        app = lambda name, sec=60: s.run(sec, proc="claude", title="claude", raw_title="Claude",
                                         ui_raw=lambda aid: asked.append(aid) or name)
        app("Timeprint (Windows Time Logger) - Claude Code")
        app("Holiday Plans - Claude")
        app("Claude")                                                               # no conversation open
        app("")                                                                     # element not readable
        s.run(60, proc="chrome", title="x", raw_title="X", addr=lambda cls: "claude.ai/chat/1",
              ui_raw=lambda aid: "Must Not Be Read")                                # browser: the option does not apply
        self.assertEqual(s.db.execute("select tool, variant from segments order by id").fetchall(),
                         [("Claude", "Timeprint (Windows Time Logger)"), ("Claude", "Holiday Plans"), ("Claude", ""),
                          ("Claude", "")])                                          # last row: the browser segment
        self.assertEqual(set(asked), {"RootWebArea"})                               # only that one element is read
        self.assertNotIn("must not", "\n".join(s.db.iterdump()).lower())

    def test_browser_domain_whitelist(self):
        s = Sim()
        visits = [("https://github.com/acme/claude-notes", "claude notes", "GitHub"),     # domain beats title keyword
                  ("gist.github.com/x", "x", "GitHub"),                                    # subdomain
                  ("claude.ai/chat/123", "untitled", "Claude"),
                  ("secretbank.example/login?user=me", "my bank", "Other"),                # not whitelisted
                  ("how to hide claude money", "new tab", "Other"),                        # query being typed
                  ("", "claude - something", "Claude")]                                    # no address -> title fallback
        for address, title, _ in visits:
            s.run(60, proc="chrome", title=title, addr=lambda cls, a=address: a)
        got = [r[0] for r in s.db.execute("select tool from segments order by id")]
        self.assertEqual(got, ["GitHub", "Claude", "Other", "Claude"])                     # equal neighbours merge
        dump = "\n".join(s.db.iterdump()).lower()
        for secret in ("secretbank", "acme", "gist", "chat/123", "hide", "user=me"):
            self.assertNotIn(secret, dump)
        self.assertEqual(tracker.domain_of("https://www.X.com:443/home?a=1"), "x.com")

    def test_discovery_mode_and_assigning_a_site(self):
        import json, os, tempfile, webui
        s = Sim()
        visit = lambda addr, sec: s.run(sec, proc="chrome", title="t", addr=lambda cls: addr)
        visit("docs.example.com/d/secret-doc", 300)
        self.assertEqual(s.db.execute("select tool, variant from segments").fetchone(), ("Other", ""))   # off by default
        s.cfg.cfg = dict(s.cfg.cfg, discover_domains=True)
        visit("docs.example.com/d/secret-doc", 300)
        self.assertEqual(s.db.execute("select tool, variant from segments order by id desc").fetchone(),
                         ("Other", "docs.example.com"))                                    # host only, no path
        self.assertNotIn("secret-doc", "\n".join(s.db.iterdump()))
        with tempfile.TemporaryDirectory() as d:                                           # assign through the web UI logic
            cfg_path, db_path = os.path.join(d, "config.json"), os.path.join(d, "a.db")
            json.dump(s.cfg.cfg, open(cfg_path, "w", encoding="utf-8"))
            disk = tracker.open_db(db_path)
            s.db.backup(disk)
            disk.close()
            old = tracker.CONFIG_PATH
            tracker.CONFIG_PATH = cfg_path
            try:
                n = webui.assign_site("example.com", "Docs", "My company", db_path)
                with self.assertRaises(ValueError):
                    webui.assign_site("not a domain", "Docs", "My company", db_path)
                with self.assertRaises(ValueError):
                    webui.assign_site("example.com", "Fresh", "No such context", db_path)
                webui.assign_site("example.org", "Wiki", "Learning", db_path, new_context=True)   # new category + new context
                new_cfg = json.load(open(cfg_path, encoding="utf-8"))
            finally:
                tracker.CONFIG_PATH = old
            self.assertEqual(n, 1)
            disk = tracker.open_db(db_path)
            self.assertEqual(disk.execute("select tool, context, orig_tool from segments_effective where variant<>''").fetchone(),
                             ("Docs", "My company", "Other"))
            disk.close()
            self.assertEqual(webui.forget_sites(db_path), 1)                               # stored names can be erased
        self.assertIn({"tool": "Docs", "process": [], "title": [], "domain": ["example.com"]}, new_cfg["tools"])
        self.assertIn("Docs", next(c for c in new_cfg["contexts"] if c["context"] == "My company")["tool"])
        self.assertIn({"context": "Learning", "title": [], "process": [], "tool": ["Wiki"]}, new_cfg["contexts"])
        s.cfg.cfg = new_cfg
        visit("example.org/x", 300)
        self.assertEqual(s.db.execute("select tool, context from segments order by id desc").fetchone(), ("Wiki", "Learning"))
        visit("docs.example.com/d/other", 300)                                             # from now on classified directly
        self.assertEqual(s.db.execute("select tool, context, variant from segments order by id desc").fetchone(),
                         ("Docs", "My company", ""))

    def test_categories_table_edits(self):
        import copy, json, tempfile, webui
        s = Sim()
        s.cfg.cfg = dict(copy.deepcopy(CFG), discover_domains=True)
        s.run(60, proc="excel", title="client budget")                        # Other, context from the title keyword
        s.run(60, proc="chrome", title="t", addr=lambda cls: "shop.example.com/x")
        s.run(60, proc="claude", title="claude")
        with tempfile.TemporaryDirectory() as d:
            cfg_path, db_path = os.path.join(d, "config.json"), os.path.join(d, "a.db")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(s.cfg.cfg, f)
            disk = tracker.open_db(db_path)
            s.db.backup(disk)
            disk.close()
            old, tracker.CONFIG_PATH = tracker.CONFIG_PATH, cfg_path
            try:
                self.assertEqual(webui.move_item("process", "excel", "", "Home", db_path, new_context=True), 1)   # no category
                self.assertEqual(webui.move_item("domain", "example.com", "", "Home", db_path), 1)
                self.assertEqual(webui.move_item("process", "claude", "AI", "My company", db_path), 1)  # new category; Claude keeps claude.ai
                self.assertEqual(webui.save_tool("AI", "Assistants", "Home", db_path, category="Dev"), 1)           # rename + move
                for bad in (("process", "chrome", "X", "Home"), ("process", "excel", "X", "Nowhere"), ("file", "x", "X", "Home")):
                    with self.assertRaises(ValueError):
                        webui.move_item(*bad, db_path)
                with self.assertRaises(ValueError):
                    webui.save_tool("Assistants", "GitHub", "Home", db_path)                        # name taken
                cfg = json.load(open(cfg_path, encoding="utf-8"))
                disk = tracker.open_db(db_path)
                self.assertEqual(disk.execute("select app, tool, context from segments_effective where end_ts>start_ts order by id").fetchall(),
                                 [("excel", "Other", "Home"), ("chrome", "Other", "Home"), ("claude", "Assistants", "Home")])
                disk.close()
                self.assertEqual(webui.move_item("process", "claude", "", "Unassigned", db_path), 1)    # back to not assigned
                after = json.load(open(cfg_path, encoding="utf-8"))
            finally:
                tracker.CONFIG_PATH = old
        home = next(c for c in cfg["contexts"] if c["context"] == "Home")
        self.assertEqual((home["process"], home["domain"], home["tool"]), (["excel"], ["example.com"], ["Assistants"]))
        self.assertEqual(next(r for r in cfg["tools"] if r["tool"] == "Assistants")["process"], ["claude"])
        self.assertEqual(next(r for r in cfg["tools"] if r["tool"] == "Assistants")["category"], "Dev")
        self.assertEqual({r["category"] for r in tools.daily_summary(s.db, {"Claude": "Dev"}) if r["tool"] == "Claude"}, {"Dev"})
        self.assertNotIn("Assistants", [r["tool"] for r in after["tools"]])     # emptied category disappears
        self.assertNotIn("Assistants", next(c for c in after["contexts"] if c["context"] == "Home")["tool"])
        s.cfg.cfg = cfg                                                         # the tracker now classifies the same way
        s.run(60, proc="excel", title="client budget")                          # the explicit program rule beats the title keyword
        s.run(60, proc="chrome", title="t", addr=lambda cls: "shop.example.com/y")
        self.assertEqual(s.db.execute("select tool, context, variant from segments order by id desc limit 2").fetchall(),
                         [("Other", "Home", ""), ("Other", "Home", "")])        # assigned website: its name is no longer stored

    def test_names_switch_and_name_rules(self):
        import copy, json, tempfile, webui
        s = Sim()
        s.cfg.cfg = dict(copy.deepcopy(CFG), tools=copy.deepcopy(CFG["tools"]) + [
            {"tool": "Excel", "process": ["excel"], "title": [], "domain": [], "category": "Office"}])
        tab = lambda raw, address: s.run(60, proc="chrome", title=raw.lower(), raw_title=raw, addr=lambda cls: address)
        win = lambda raw, proc="excel": s.run(60, proc=proc, title=raw.lower(), raw_title=raw)
        win("Budget 2027.xlsx - Excel")                                          # switch off: no name
        tab("me/secret-repo - Google Chrome", "github.com/me/secret-repo")
        with tempfile.TemporaryDirectory() as d:
            cfg_path, db_path = os.path.join(d, "config.json"), os.path.join(d, "a.db")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(s.cfg.cfg, f)
            old, tracker.CONFIG_PATH = tracker.CONFIG_PATH, cfg_path
            try:
                for t in ("excel", "GitHub"):
                    webui.set_record_names(t, True)
                webui.set_record_names("GrokBot", False)
                webui.set_ai_tool("Excel", True)
                with self.assertRaises(ValueError):
                    webui.set_record_names("Nothing", True)
                s.cfg.cfg = json.load(open(cfg_path, encoding="utf-8"))
                win("Budget 2027.xlsx - Excel")
                win("Invoice 12 for someone@example.com - Excel")
                tab("me/timeprint: tracker - Google Chrome", "github.com/me/timeprint")
                tab("GitHub pricing - Google Chrome", "example.com/x")           # another website: not GitHub's own tab
                s.run(60, proc="grok bot", title="x", ui=lambda aid: "scout")    # switched off: the bot is not stored
                disk = tracker.open_db(db_path)
                s.db.backup(disk)
                disk.close()
                self.assertEqual(webui.save_name_rule("Excel", "budget", "contains", "Finance", "Client", db_path), 1)
                self.assertEqual(webui.save_name_rule("excel", "Invoice 12 for", "exact", "Sales", "", db_path), 0)
                self.assertEqual(webui.save_name_rule("Excel", "invoice", "contains", "Finance", "Home", db_path, new_context=True), 1)
                for bad in (("Nothing", "x"), ("Excel", ""), ("Excel", "x", "regex"), ("Excel", "x", "exact", "", "No such")):
                    with self.assertRaises(ValueError):
                        webui.save_name_rule(*bad, db_path=db_path)
                cfg = json.load(open(cfg_path, encoding="utf-8"))
                disk = tracker.open_db(db_path)
                seen = disk.execute("select tool, variant, context from segments_effective where end_ts>start_ts order by id").fetchall()
                rows = tools.daily_summary(disk, {"Excel": "Office"}, cfg["names"])
                disk.close()
                self.assertEqual(webui.save_name_rule("Excel", "budget", "contains", "", "", db_path), 1)   # removed: back to the tool's context
                self.assertEqual(webui.save_tool("Excel", "Sheets", "", db_path), 3)
                after = json.load(open(cfg_path, encoding="utf-8"))
            finally:
                tracker.CONFIG_PATH = old
        self.assertEqual(seen, [("Excel", "", "Unassigned"), ("GitHub", "", "Unassigned"),
                                ("Excel", "Budget 2027.xlsx", "Client"), ("Excel", "Invoice 12 for", "Home"),
                                ("GitHub", "me/timeprint: tracker", "Unassigned"), ("Other", "", "Unassigned"),
                                ("GrokBot", "", "My company")])
        self.assertEqual({(r["conversation"], r["category"]) for r in rows if r["tool"] == "Excel"},
                         {("", "Office"), ("Budget 2027.xlsx", "Finance"), ("Invoice 12 for", "Sales")})   # the whole name wins
        self.assertEqual([(r["tool"], r["name"]) for r in after["names"]], [("Sheets", "Invoice 12 for"), ("Sheets", "invoice")])
        self.assertEqual(tracker.category_of(cfg, "Excel", "My BUDGET"), "Finance")
        self.assertEqual(tracker.category_of(cfg, "Excel", "notes"), "Office")
        ai = lambda **r: tracker.is_ai_tool(cfg, dict(tool="T", **r))
        self.assertEqual([ai(category="AI - generic"), ai(category="Air travel"), ai(category="AI", ai=False), ai(ai=True)],
                         [True, False, False, True])
        self.assertTrue(next(r for r in cfg["tools"] if r["tool"] == "Excel")["ai"])
        dump = "\n".join(s.db.iterdump()).lower()
        for secret in ("secret-repo", "someone@example.com", "github pricing"):
            self.assertNotIn(secret, dump)
        s.cfg.cfg = cfg                                                         # the tracker now gives the context itself
        win("Budget 2028.xlsx - Excel")
        self.assertEqual(s.db.execute("select variant, context from segments order by id desc limit 1").fetchall(),
                         [("Budget 2028.xlsx", "Client")])

    def test_clock_jump_back_never_overlaps(self):
        s = Sim()
        s.run(600)
        s.jump(-300)
        s.run(900)
        self.assertClean(s)

    def test_long_run_random_soak(self):
        """14 simulated days of random use: work, idle time, locks, sleeps, restarts."""
        random.seed(7)
        s = Sim()
        first = s.now
        end = first + timedelta(days=14)
        procs = [("claude", "claude"), ("chrome", "client portal"), ("grok bot", "grok bot"), ("excel", "x"), ("teams", "call"), ("", "")]
        while s.now < end:
            r = random.random()
            if r < 0.55:
                p, t = random.choice(procs)
                s.run(random.choice([5, 30, 120, 900, 2400]), proc=p, title=t, idle=0, locked=False)
            elif r < 0.75:
                s.run(random.choice([120, 600, 2400]), idle_grows=True, locked=False)
            elif r < 0.85:
                s.run(random.choice([60, 1200]), locked=True)
            elif r < 0.93:
                d = random.choice([400, 3600, 9 * 3600])
                s.events.append((s.now + timedelta(seconds=random.randint(0, 30)), "off", "standby"))
                s.events.append((s.now + timedelta(seconds=d - random.randint(0, 30)), "on", "resume"))
                s.jump(d)
            else:
                d = random.choice([3, 90, 7200, 30 * 3600])
                if d > 3600 and random.random() < 0.6:
                    s.events.append((s.now + timedelta(seconds=60), "off", "shutdown"))
                    s.events.append((s.now + timedelta(seconds=d - 120), "on", "boot"))
                s.jump(d)
                s.boot()
        self.assertClean(s, first)
        _, days = tools.audit(s.db)
        full = sorted(days)[1:-1]
        self.assertGreaterEqual(len(full), 12)
        for d in full:                                    # every full day adds up to exactly 24 h
            self.assertEqual(sum(days[d].values()), 86400, d)


if __name__ == "__main__":
    unittest.main(verbosity=1)
