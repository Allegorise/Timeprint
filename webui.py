"""Local web UI of Timeprint: serves the live report and saves category assignments.

Listens on 127.0.0.1 only (never reachable from the network). Every change needs a random token
that only the served page knows, and requests with a foreign Host header are refused, so other
websites cannot read the report or change the rules. Standard library only.
"""
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import report
import tools
import tracker

DOMAIN_RE = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")
_config_lock = threading.Lock()


def _load():
    with open(tracker.CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


def _save(cfg):
    tmp = tracker.CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    for attempt in range(20):                     # atomic; the tracker reloads it on its next sample
        try:
            os.replace(tmp, tracker.CONFIG_PATH)
            return
        except PermissionError:                   # Windows: a virus scanner or indexer holds the file for a moment
            if attempt == 19:
                raise
            time.sleep(.05)


def _bad_name(name):
    return not name or len(name) > 40 or bool(re.search(r"[\x00-\x1f<>\"]", name))


def _context_for(cfg, context, new_context):
    """The canonical name of `context`. An unknown one is created only when `new_context` is set
    (so a typo cannot create one)."""
    default = cfg.get("default_context", "Unassigned")
    names = [c["context"] for c in cfg.get("contexts", [])] + [default]
    same = next((c for c in names if c.lower() == context.lower()), None)
    if same:
        return same
    if new_context and not _bad_name(context):
        cfg.setdefault("contexts", []).append({"context": context, "title": [], "process": [], "tool": []})
        return context
    raise ValueError("unknown context")


def _put_tool(cfg, tool, context):
    """A category belongs to exactly one context (none = the default context)."""
    for c in cfg.get("contexts", []):
        c["tool"] = [t for t in c.get("tool", []) if t != tool]
        if c["context"] == context:
            c["tool"].append(tool)


def _tool_context(cfg, tool):
    return next((c["context"] for c in cfg.get("contexts", []) if tool in c.get("tool", [])),
                cfg.get("default_context", "Unassigned"))


def _relabel(db_path, where, args, note, **new):
    """Re-labels already recorded active segments through the corrections log (the original stays)."""
    db = tracker.open_db(db_path or tracker.DB_PATH)
    try:
        ids = [r[0] for r in db.execute("select id from segments_effective where kind='active' and " + where, args)]
        return tools.apply_fix(db, ids, note=note, **new)
    finally:
        db.close()


def move_item(kind, name, tool="", context="", db_path=None, new_context=False, category=""):
    """Assigns a program (kind 'process') or a website (kind 'domain').
    With `tool`: the item joins that tool (created if new, then placed into `context` and
    `category`; an existing tool keeps its own). Without `tool`: the item is assigned straight to
    `context` with no category; the default context means "not assigned at all".
    Recorded segments of the item are re-labelled. Returns the number of corrected segments."""
    if kind not in ("process", "domain"):
        raise ValueError("invalid item type")
    name, tool, context = name.strip().lower(), tool.strip(), context.strip()
    if kind == "domain":
        name = name[4:] if name.startswith("www.") else name
        if not DOMAIN_RE.fullmatch(name):
            raise ValueError("not a valid website name")
    elif _bad_name(name):
        raise ValueError("invalid program name")
    if tool.lower() == "other":
        tool = ""
    if tool and _bad_name(tool):
        raise ValueError("invalid tool name")
    category = category.strip()
    if category and _bad_name(category):
        raise ValueError("invalid category name")
    with _config_lock:
        cfg = _load()
        default = cfg.get("default_context", "Unassigned")
        if kind == "process" and name in cfg.get("browsers", []):
            raise ValueError("a browser cannot be assigned as a whole; assign its websites")
        old = "Other"
        for r in cfg["tools"]:
            if name in r.get(kind, []):
                old = r["tool"]
                r[kind].remove(name)
        for c in cfg.get("contexts", []):
            if name in c.get(kind, []):
                c[kind].remove(name)
        if tool:
            rule = next((r for r in cfg["tools"] if r["tool"].lower() == tool.lower()), None)
            if rule is None:
                rule = {"tool": tool, "process": [], "title": [], "domain": []}
                if category:
                    rule["category"] = _category_for(cfg, category)
                cfg["tools"].append(rule)
                context = _context_for(cfg, context or default, new_context)
                _put_tool(cfg, tool, context)
            else:
                context = _tool_context(cfg, rule["tool"])
            tool = rule["tool"]
            rule.setdefault(kind, []).append(name)
        else:
            context = _context_for(cfg, context or default, new_context)
            if context != default:
                next(c for c in cfg["contexts"] if c["context"] == context).setdefault(kind, []).append(name)
        for r in [r for r in cfg["tools"] if r["tool"] == old != tool]:      # a category left with no rule disappears
            if not (r.get("process") or r.get("domain") or r.get("title")):
                cfg["tools"].remove(r)
                _put_tool(cfg, old, None)
        _save(cfg)
    label = dict(tool=tool or "Other", context=context)
    if kind == "domain":
        return _relabel(db_path, "tool in (?, 'Other') and (variant=? or variant like ?)", (old, name, "%." + name),
                        f"website {name} assigned in report", **label)
    return _relabel(db_path, "tool=? and app=?", (old, name), f"program {name} assigned in report", **label)


def assign_site(domain, tool, context, db_path=None, new_context=False):
    """Discovery form: assigns a website; see move_item."""
    return move_item("domain", domain, tool, context, db_path, new_context)


def _category_for(cfg, category):
    """An existing category keeps its spelling (so 'marketing' joins 'Marketing')."""
    return next((r["category"] for r in cfg["tools"] if r.get("category", "").lower() == category.lower()), category)


def save_tool(tool, name="", context="", db_path=None, new_context=False, category=None):
    """Renames tool `tool` to `name`, moves it into `context` and/or sets its `category` (the
    group above tools, e.g. Communication; '' = none, None = unchanged). The category lives only
    in config.json and is applied when a report or export is made. Recorded segments follow a
    rename or move: all get the new name; those in the tool's old context get the new context."""
    name, context = name.strip(), context.strip()
    if category is not None and category.strip() and _bad_name(category.strip()):
        raise ValueError("invalid category name")
    with _config_lock:
        cfg = _load()
        rule = next((r for r in cfg["tools"] if r["tool"].lower() == tool.strip().lower()), None)
        if rule is None:
            raise ValueError("unknown tool")
        old, name = rule["tool"], name or rule["tool"]
        if _bad_name(name) or name.lower() == "other":
            raise ValueError("invalid tool name")
        if name.lower() != old.lower() and any(r["tool"].lower() == name.lower() for r in cfg["tools"]):
            raise ValueError("a tool with this name already exists")
        if category is not None:
            rule.pop("category", None)
            if category.strip():
                rule["category"] = _category_for(cfg, category.strip())
        old_ctx = _tool_context(cfg, old)
        context = _context_for(cfg, context or old_ctx, new_context)
        rule["tool"] = name
        for n in cfg.get("names", []):                # its window / chat name rules follow the rename
            if n.get("tool") == old:
                n["tool"] = name
        _put_tool(cfg, old, None)
        _put_tool(cfg, name, context)
        _save(cfg)
    note = f"tool {old} edited in report"
    return (_relabel(db_path, "tool=? and context=?", (old, old_ctx), note, tool=name, context=context)
            + _relabel(db_path, "tool=?", (old,), note, tool=name))


def set_record_names(tool, on):
    """The switch 'record window / tab names' of one tool. Off = no name is stored for it from now
    on (names already stored stay in the database)."""
    with _config_lock:
        cfg = _load()
        rule = next((r for r in cfg["tools"] if r["tool"].lower() == tool.strip().lower()), None)
        if rule is None:
            raise ValueError("unknown tool")
        rule["record_names"] = bool(on)
        _save(cfg)


def set_ai_tool(tool, on):
    """The tick 'AI tool': time in this tool counts as work with AI in the report."""
    with _config_lock:
        cfg = _load()
        rule = next((r for r in cfg["tools"] if r["tool"].lower() == tool.strip().lower()), None)
        if rule is None:
            raise ValueError("unknown tool")
        rule["ai"] = bool(on)
        _save(cfg)


def save_name_rule(tool, name, match="exact", category="", context="", db_path=None, new_context=False):
    """Maps a window / chat name of `tool` to its own category and/or context. `match` 'exact' =
    the whole name, 'contains' = every name containing the text. Both empty = the rule is removed.
    The category is applied when a report or export is made; the context is stored with the time,
    so the already recorded segments with such a name are re-labelled. Returns their number."""
    tool, name, category, context = tool.strip(), " ".join(name.split()), category.strip(), context.strip()
    if match not in ("exact", "contains"):
        raise ValueError("invalid match type")
    if not name or len(name) > 80 or re.search(r"[\x00-\x1f]", name):
        raise ValueError("invalid name")
    if category and _bad_name(category):
        raise ValueError("invalid category name")
    with _config_lock:
        cfg = _load()
        rule = next((r for r in cfg["tools"] if r["tool"].lower() == tool.lower()), None)
        if rule is None:
            raise ValueError("unknown tool")
        tool = rule["tool"]
        if category:
            category = next((r["category"] for r in cfg.get("names", []) if r.get("category", "").lower() == category.lower()),
                            _category_for(cfg, category))
        if context:
            context = _context_for(cfg, context, new_context)
        names = [r for r in cfg.get("names", [])
                 if not (r.get("tool") == tool and r.get("match", "exact") == match and r.get("name", "").lower() == name.lower())]
        if category or context:
            entry = {"tool": tool, "match": match, "name": name}
            if category:
                entry["category"] = category
            if context:
                entry["context"] = context
            names.append(entry)
        cfg["names"] = names
        own = _tool_context(cfg, tool)
        _save(cfg)
    low = name.lower()
    db = tracker.open_db(db_path or tracker.DB_PATH)
    try:
        todo = {}
        for i, variant, ctx in db.execute(
                "select id, variant, context from segments_effective where kind='active' and tool=? and variant<>''", (tool,)):
            v = variant.lower()
            if not (v == low if match == "exact" else low in v):
                continue
            want = tracker.name_rule(cfg, tool, variant, "context") or own
            if want != ctx:
                todo.setdefault(want, []).append(i)
        return sum(tools.apply_fix(db, ids, context=c, note=f"name rule for {tool} saved in report") for c, ids in todo.items())
    finally:
        db.close()


def set_discovery(on):
    with _config_lock:
        cfg = _load()
        cfg["discover_domains"] = bool(on)
        _save(cfg)


def forget_sites(db_path=None):
    """Erases the stored website names of unclassified ('Other') segments. Returns the row count."""
    db = tracker.open_db(db_path or tracker.DB_PATH)
    try:
        n = db.execute("update segments set variant='' where tool='Other' and variant<>''").rowcount
        db.commit()
        return n
    finally:
        db.close()


class _Handler(BaseHTTPRequestHandler):
    token = ""
    port = 0
    log = staticmethod(lambda m: None)

    def log_message(self, *args):                 # no access log (it would contain nothing useful)
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _local(self):
        return self.headers.get("Host", "") in (f"127.0.0.1:{self.port}", f"localhost:{self.port}")

    def do_GET(self):
        if not self._local():
            return self._send(403, '{"error":"forbidden"}')
        if self.path.split("?")[0] != "/":
            return self._send(404, '{"error":"not found"}')
        try:
            html, _ = report.build(api_token=self.token)
            self._send(200, html, "text/html; charset=utf-8")
        except Exception as e:
            self.log(f"web ui: report failed: {e}")
            self._send(500, "Report could not be generated; see tracker.log.", "text/plain; charset=utf-8")

    def do_POST(self):
        if not self._local() or not secrets.compare_digest(self.headers.get("X-Token", ""), self.token):
            return self._send(403, '{"error":"forbidden"}')
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length > 10_000:
                raise ValueError("request too large")
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path == "/assign":
                n = assign_site(str(body.get("domain", "")), str(body.get("tool", "")), str(body.get("context", "")),
                                new_context=bool(body.get("new_context")))
                self.log(f"web ui: website assigned to '{body.get('tool')}' / '{body.get('context')}', {n} segments corrected")
                out = {"ok": True, "corrected": n}
            elif self.path == "/item":
                n = move_item(str(body.get("kind", "")), str(body.get("name", "")), str(body.get("tool", "")),
                              str(body.get("context", "")), new_context=bool(body.get("new_context")),
                              category=str(body.get("category", "")))
                self.log(f"web ui: {body.get('kind')} moved to '{body.get('tool')}' / '{body.get('context')}', {n} segments corrected")
                out = {"ok": True, "corrected": n}
            elif self.path == "/tool":
                n = save_tool(str(body.get("tool", "")), str(body.get("name", "")), str(body.get("context", "")),
                              new_context=bool(body.get("new_context")),
                              category=None if body.get("category") is None else str(body["category"]))
                self.log(f"web ui: tool '{body.get('tool')}' saved as '{body.get('name')}' / '{body.get('context')}', {n} segments corrected")
                out = {"ok": True, "corrected": n}
            elif self.path == "/record":
                set_record_names(str(body.get("tool", "")), bool(body.get("on")))
                self.log(f"web ui: window / tab names of '{body.get('tool')}' {'on' if body.get('on') else 'off'}")
                out = {"ok": True}
            elif self.path == "/ai":
                set_ai_tool(str(body.get("tool", "")), bool(body.get("on")))
                self.log(f"web ui: '{body.get('tool')}' {'is' if body.get('on') else 'is not'} an AI tool")
                out = {"ok": True}
            elif self.path == "/name":
                n = save_name_rule(str(body.get("tool", "")), str(body.get("name", "")), str(body.get("match", "exact")),
                                   str(body.get("category", "")), str(body.get("context", "")),
                                   new_context=bool(body.get("new_context")))
                self.log(f"web ui: name rule for '{body.get('tool')}' saved, {n} segments corrected")   # the name itself is not logged
                out = {"ok": True, "corrected": n}
            elif self.path == "/discovery":
                set_discovery(bool(body.get("on")))
                self.log(f"web ui: discovery mode {'on' if body.get('on') else 'off'}")
                out = {"ok": True}
            elif self.path == "/forget":
                out = {"ok": True, "cleared": forget_sites()}
                self.log(f"web ui: stored website names erased ({out['cleared']} segments)")
            else:
                return self._send(404, '{"error":"not found"}')
            self._send(200, json.dumps(out))
        except ValueError as e:
            self._send(400, json.dumps({"error": str(e)}))
        except Exception as e:
            self.log(f"web ui: {e}")
            self._send(500, json.dumps({"error": "internal error"}))


def start(port, log=lambda m: None):
    """Starts the local web UI in a background thread. Returns its URL, or None if the port is taken."""
    handler = type("Handler", (_Handler,), {"token": secrets.token_urlsafe(24), "port": port, "log": staticmethod(log)})
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    except OSError as e:
        log(f"web ui: cannot listen on 127.0.0.1:{port} ({e}); the report stays a static file")
        return None
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="webui", daemon=True).start()
    url = f"http://127.0.0.1:{port}/"
    log(f"web ui: {url}")
    return url
