"""Timeprint (activity tracker) - records ONLY time and the category of the active window.

Stored:      start, end, state, tool (ChatGPT/Claude/...), context (My company/Client work/Personal),
             optionally the program name (exe) and the version of the rules used to classify.
NOT stored:  keystrokes, content, screenshots, and window titles - with one opt-in exception:
             a tool marked `variant_from_title` in config.json (e.g. ChatGPT) stores the NAME of
             its browser tab (the conversation name) so time can be split per conversation;
             `variant_from_ui_title` does the same for a desktop app (e.g. Claude) by reading
             the name of ONE window element (the page title), never the messages.
             Otherwise a title is read in memory only, to pick the category.
Nothing is sent off this computer.

States (column kind):
  active     - the user is working in a window
  idle       - tracker runs but there is no input (detail no_input) / screen locked (detail locked)
  off        - computer sleeps / hibernates / is shut down (detail standby|sleep|shutdown)
  untracked  - computer was on but the tracker was not measuring (detail tracker_not_running|no_samples)

Run:  python tracker.py   (with console output)      pythonw tracker.py   (in the background)
Standard library only, nothing to install.
"""
import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from datetime import time as dtime

TRACKER_VERSION = "2.11.0"
BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "activity.db")
CONFIG_PATH = os.path.join(BASE, "config.json")
LOG_PATH = os.path.join(BASE, "tracker.log")

# Config parts that influence the resulting data -> they go into the rules fingerprint.
RULE_KEYS = ("poll_seconds", "idle_minutes", "log_app_name", "default_context",
             "browsers", "browser_address_class", "discover_domains", "tools", "contexts", "never_idle_processes", "names")
GAP_MIN_SECONDS = 12      # a longer pause between samples (min. 2.5 samples) = tracker was not measuring (sleep, freeze)
ABSORB_SECONDS = 60       # a shorter 'untracked' edge next to a sleep span is merged into the sleep


# ───────────────────────── Windows API ─────────────────────────
if os.name == "nt":
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetForegroundWindow.restype = wt.HWND
    user32.GetWindowTextLengthW.argtypes = [wt.HWND]
    user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user32.OpenInputDesktop.restype = wt.HANDLE
    user32.OpenInputDesktop.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    user32.GetUserObjectInformationW.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD,
                                                 ctypes.POINTER(wt.DWORD)]
    user32.CloseDesktop.argtypes = [wt.HANDLE]
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.GetTickCount.restype = wt.DWORD
    kernel32.CreateMutexW.restype = wt.HANDLE
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


def idle_seconds():
    """Seconds since the last input. Only the TIME of the last input is read, never what was pressed."""
    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(info)
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0


def process_name(pid):
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.splitext(os.path.basename(buf.value))[0].lower()
        return ""
    finally:
        kernel32.CloseHandle(h)


def foreground():
    """(process_name_lower, title, hwnd) of the foreground window; ('', '', None) if there is none."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return "", "", None
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return process_name(pid.value), buf.value, hwnd


def is_locked():
    """True when the secure desktop is active (lock screen / sign-in)."""
    h = user32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
    if not h:
        return True
    try:
        buf = ctypes.create_unicode_buffer(256)
        need = wt.DWORD()
        if not user32.GetUserObjectInformationW(h, 2, buf, ctypes.sizeof(buf), ctypes.byref(need)):  # UOI_NAME
            return False
        return buf.value.lower() != "default"
    finally:
        user32.CloseDesktop(h)


def sample():
    proc, raw, hwnd = foreground()
    return {"proc": proc, "title": raw.lower(), "raw_title": raw, "idle": idle_seconds(),
            "locked": proc in ("lockapp", "logonui") or is_locked(),
            "ui": lambda automation_id: _last_seen.keep(hwnd, automation_id, _ui_reader.name_of(hwnd, automation_id).lower()),
            "ui_raw": lambda automation_id: _ui_reader.name_of(hwnd, automation_id),
            "addr": lambda class_name: _ui_reader.value_of_class(hwnd, class_name)}


_EVENT_QUERY = (
    "*[System[TimeCreated[@SystemTime>='{a}' and @SystemTime<='{b}'] and ("
    "(Provider[@Name='Microsoft-Windows-Kernel-General'] and (EventID=12 or EventID=13)) or "
    "(Provider[@Name='Microsoft-Windows-Kernel-Power'] and (EventID=42 or EventID=506 or EventID=507)) or "
    "(Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1))]]")
# (provider suffix, event id) -> (type, label). Kernel-Power 107 is deliberately not read:
# after hibernation its timestamp is unreliable (written before the clock is corrected).
_EVENT_MAP = {("Kernel-General", 13): ("off", "shutdown"), ("Kernel-General", 12): ("on", "boot"),
              ("Kernel-Power", 42): ("off", "sleep"), ("Kernel-Power", 506): ("off", "standby"),
              ("Kernel-Power", 507): ("on", "resume"), ("Power-Troubleshooter", 1): ("on", "resume")}


def power_events(a, b):
    """Sleep/shutdown/boot events from the Windows System log within a-b (local time).
    Only the time and type of each event are read. Returns [(datetime, 'off'|'on', label)]."""
    def utc(d):
        return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    q = _EVENT_QUERY.format(a=utc(a - timedelta(seconds=2)), b=utc(b + timedelta(seconds=2)))
    res = subprocess.run(["wevtutil", "qe", "System", "/q:" + q, "/f:xml"], capture_output=True,
                         timeout=30, creationflags=0x08000000)  # CREATE_NO_WINDOW
    xml = res.stdout.decode("utf-8", "replace")
    out = []
    for ev in re.findall(r"<Event[ >].*?</Event>", xml, flags=re.S):
        prov = re.search(r"<Provider Name='Microsoft-Windows-([^']+)'", ev)
        eid = re.search(r"<EventID[^>]*>(\d+)</EventID>", ev)
        ts = re.search(r"<TimeCreated SystemTime='([^']+)'", ev)
        if not (prov and eid and ts):
            continue
        hit = _EVENT_MAP.get((prov.group(1), int(eid.group(1))))
        if not hit:
            continue
        t = datetime.fromisoformat(ts.group(1)[:19] + "+00:00").astimezone().replace(tzinfo=None)
        out.append((t, hit[0], hit[1]))
    return sorted(out)


# ───────────────────────── reading one named window element (UI Automation) ─────────────────────────
class _VARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("val", ctypes.c_void_p), ("pad", ctypes.c_void_p)]


class _GUID(ctypes.Structure):
    _fields_ = [("a", wt.DWORD), ("b", wt.WORD), ("c", wt.WORD), ("d", ctypes.c_ubyte * 8)]

    def __init__(self, a, b, c, *d):
        super().__init__(a, b, c, (ctypes.c_ubyte * 8)(*d))


def _com(ptr, index, *argtypes):
    """A COM interface method by its vtable index."""
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(vtbl[index])


class UiReader:
    """Reads ONE property of a single window element: the name of the element with a given
    AutomationId (e.g. the heading holding the bot name) or the value of the element with a given
    class (the browser address bar). Reads nothing else from the window. The result is never
    stored - it is only compared with the whitelist in the config."""

    def __init__(self):
        self.uia = None
        self.failed = False

    def _init(self):
        ole32 = ctypes.WinDLL("ole32")
        ole32.CoInitializeEx(None, 0)
        ole32.CoCreateInstance.argtypes = [ctypes.POINTER(_GUID), ctypes.c_void_p, wt.DWORD,
                                           ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
        clsid = _GUID(0xff48dba4, 0x60ef, 0x4201, 0xaa, 0x87, 0x54, 0x10, 0x3e, 0xef, 0x59, 0x4e)   # CUIAutomation
        iid = _GUID(0x30cbe57d, 0xd9d0, 0x452a, 0xab, 0x13, 0x7a, 0xc5, 0xac, 0x48, 0x25, 0xee)     # IUIAutomation
        p = ctypes.c_void_p()
        if ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(p)) < 0 or not p:
            raise OSError("UI Automation is not available")
        self.uia = p
        self.oleaut = ctypes.WinDLL("oleaut32")
        self.oleaut.SysAllocString.restype = ctypes.c_void_p
        self.oleaut.SysAllocString.argtypes = [wt.LPCWSTR]
        self.oleaut.SysFreeString.argtypes = [ctypes.c_void_p]
        self.oleaut.VariantClear.argtypes = [ctypes.POINTER(_VARIANT)]

    def _read(self, hwnd, find_prop, find_value, want_value):
        """Finds the first descendant of hwnd whose property find_prop equals find_value and returns
        its name (want_value=False) or its value (want_value=True); '' if not found."""
        if self.failed or not hwnd:
            return ""
        try:
            if self.uia is None:
                self._init()
        except OSError:
            self.failed = True
            return ""
        root, cond, el, out = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        bstr = self.oleaut.SysAllocString(find_value)
        result = _VARIANT()
        try:
            # IUIAutomation::ElementFromHandle (6), ::CreatePropertyCondition (23)
            if _com(self.uia, 6, wt.HWND, ctypes.POINTER(ctypes.c_void_p))(self.uia, hwnd, ctypes.byref(root)) < 0 or not root:
                return ""
            var = _VARIANT(8, 0, 0, 0, bstr, None)                       # VT_BSTR
            if _com(self.uia, 23, ctypes.c_int, _VARIANT, ctypes.POINTER(ctypes.c_void_p))(
                    self.uia, find_prop, var, ctypes.byref(cond)) < 0 or not cond:
                return ""
            # IUIAutomationElement::FindFirst (5) in descendants
            if _com(root, 5, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
                    root, 4, cond, ctypes.byref(el)) < 0 or not el:
                return ""
            if want_value:                                               # ::GetCurrentPropertyValue (10)
                if _com(el, 10, ctypes.c_int, ctypes.POINTER(_VARIANT))(el, 30045, ctypes.byref(result)) < 0:
                    return ""                                            # 30045 = UIA_ValueValuePropertyId
                return ctypes.wstring_at(result.val) if result.vt == 8 and result.val else ""
            if _com(el, 23, ctypes.POINTER(ctypes.c_void_p))(el, ctypes.byref(out)) < 0 or not out:   # ::get_CurrentName
                return ""
            return ctypes.wstring_at(out.value)
        finally:
            for p in (el, cond, root):
                if p:
                    _com(p, 2)(p)                                        # Release
            if out:
                self.oleaut.SysFreeString(out)
            self.oleaut.VariantClear(ctypes.byref(result))
            self.oleaut.SysFreeString(bstr)

    def name_of(self, hwnd, automation_id):
        """Name of the element with the given AutomationId in window hwnd, or '' if not found."""
        return self._read(hwnd, 30011, automation_id, False)             # UIA_AutomationIdPropertyId

    def value_of_class(self, hwnd, class_name):
        """Value of the element with the given class name in window hwnd, or '' if not found."""
        return self._read(hwnd, 30012, class_name, True)                 # UIA_ClassNamePropertyId


def domain_of(address):
    """'https://www.x.com/home?a=1' -> 'x.com'. Anything that is not a plain host name gives ''
    (e.g. a search query being typed into the address bar)."""
    host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", address.strip().lower())
    host = re.split(r"[/?#]", host, 1)[0].split("@")[-1].split(":")[0]
    host = host[4:] if host.startswith("www.") else host
    return host if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", host) else ""


class LastSeen:
    """An app may drop the element we read (e.g. the bot heading) while its window stays the same.
    Remembers, in memory only, the last text read per window and element and returns it while the
    element cannot be read."""

    def __init__(self):
        self.seen = {}

    def keep(self, hwnd, key, text):
        if text:
            self.seen[(hwnd, key)] = text
        return text or self.seen.get((hwnd, key), "")


_ui_reader = UiReader()
_last_seen = LastSeen()


# ───────────────────────── config and classification ─────────────────────────
def ensure_config():
    """First start: config.json (your own rules, not in git) is created from config.example.json."""
    example = os.path.join(BASE, "config.example.json")
    if not os.path.exists(CONFIG_PATH) and os.path.exists(example):
        shutil.copyfile(example, CONFIG_PATH)


def load_config(path=CONFIG_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def rules_hash(cfg):
    """Fingerprint of everything that influences the data (rules + sampling + program version)."""
    relevant = {k: cfg.get(k) for k in RULE_KEYS}
    relevant["tracker_version"] = TRACKER_VERSION
    blob = json.dumps(relevant, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


BROWSER_SUFFIX = re.compile(r"\s+[-\u2013\u2014]\s+(google chrome|chromium|microsoft.? edge|mozilla firefox|brave|opera|vivaldi|arc)\s*$", re.I)


def title_label(raw, tool):
    """The page's own name from a browser window title: without the browser name, an unread
    counter and the tool's name. '' when nothing is left (e.g. a new, unnamed chat)."""
    t = BROWSER_SUFFIX.sub("", " ".join((raw or "").split()))
    t = re.sub(r"^\(\d+\+?\)\s*", "", t)
    name = re.escape(tool)
    t = re.sub(rf"\s*[-\u2013\u2014|:]\s*{name}( \w+)?\s*$", "", t, flags=re.I)   # "- Claude", "- Claude Code"
    t = re.sub(rf"^{name}\s*[-\u2013\u2014|:]\s*", "", t, flags=re.I)
    t = re.sub(r"\S+@\S+\.\w+", "", t)                    # an e-mail address (e.g. in a mailbox title) is not kept
    t = re.sub(r"(\s*[-\u2013\u2014|:])+\s*$", "", " ".join(t.split())).strip()
    return "" if t.lower() == tool.lower() else t[:80]


def records_names(rule):
    """Is the tool allowed to store window / tab names? `record_names` (the switch in the report)
    decides; without it the older per-tool settings do."""
    if rule.get("record_names") is not None:
        return bool(rule["record_names"])
    return bool(rule.get("variant_from_title") or rule.get("variant_from_ui_title")
                or rule.get("variant_from_ui") or rule.get("variants"))


def is_ai_category(cfg, category):
    """A category that means 'AI with no topic of its own': the one named in `ai_category` or any
    whose name starts with the word AI (AI, AI - generic, ...)."""
    c = (category or "").strip().lower()
    return bool(c) and (c == cfg.get("ai_category", "AI").lower() or re.match(r"ai\b", c) is not None)


def is_ai_tool(cfg, rule):
    """Is time in this tool 'work with AI'? `ai` on the tool rule (the tick in the report) decides;
    without it a tool of an AI category is one."""
    if rule.get("ai") is not None:
        return bool(rule["ai"])
    return is_ai_category(cfg, rule.get("category"))


def name_rule(cfg, tool, variant, key):
    """The `key` ('category' or 'context') that `names` in config.json gives to this window / chat
    name of this tool, or ''. A whole-name rule wins over a 'contains' rule."""
    v = (variant or "").lower()
    if not v:
        return ""
    mine = [r for r in cfg.get("names", []) if r.get("tool") == tool and r.get("name") and r.get(key)]
    return (next((r[key] for r in mine if r.get("match") != "contains" and r["name"].lower() == v), None)
            or next((r[key] for r in mine if r.get("match") == "contains" and r["name"].lower() in v), ""))


def category_of(cfg, tool, variant=""):
    """Category of a piece of time: from its name rule, else from its tool, else ''."""
    named = name_rule(cfg, tool, variant, "category")
    if named:
        return named
    return next((r.get("category", "") for r in cfg.get("tools", []) if r["tool"] == tool), "")


def classify(cfg, proc, title, ui=None, addr=None, raw_title=None, ui_raw=None):
    """(tool, context, app, variant). The title (and, for tools with `variant_from_ui`, the name of
    one window element) is used only for matching against the keywords allowed in the config; the
    result carries a name from the config, never the text that was read. The one exception is a
    tool with `variant_from_title` (on its own website the tab name is stored as the variant),
    `variant_from_ui_title` (in its own program the name of that one window element is stored) or
    `record_names` (the switch in the report: the tab name on its own website, the window name in
    its own program). `record_names: false` stores no name at all for the tool."""
    is_browser = proc in cfg.get("browsers", [])
    tool, variant = "Other", ""
    rules = cfg.get("tools", [])
    ctxs = cfg.get("contexts", [])
    domain = ""
    if is_browser and addr and cfg.get("browser_address_class") and any(r.get("domain") for r in rules + ctxs):
        domain = domain_of(addr(cfg["browser_address_class"]))    # only the host name; never stored

    def on_domain(r):
        return any(domain == d or domain.endswith("." + d) for d in r.get("domain", []))
    # Program name and website domain are reliable and win; title keywords are the fallback.
    hit = next((r for r in rules if proc in r.get("process", []) or (domain and on_domain(r))), None)
    if hit is None and is_browser:
        hit = next((r for r in rules if any(k in title for k in r.get("title", []))), None)
    in_ctx = next((r for r in ctxs if domain and on_domain(r)), None)   # website assigned straight to a context
    if hit is None and domain and cfg.get("discover_domains") and not in_ctx:
        variant = domain                                 # discovery mode: remember the unclassified website's name
    if hit:
        tool = hit["tool"]
        text = title
        if hit.get("variant_from_ui"):                   # bot name etc. from one named window element
            text = ui(hit["variant_from_ui"]) if ui else ""
            if text:
                variant = hit.get("variant_other", "")
        for v in hit.get("variants", []):
            if any(k in text for k in v.get("title", [])):
                variant = v["variant"]
                break
        if hit.get("variant_from_title") and domain and on_domain(hit):
            variant = title_label(raw_title if raw_title is not None else title, tool)
        if hit.get("variant_from_ui_title") and proc in hit.get("process", []):
            variant = title_label(ui_raw(hit["variant_from_ui_title"]) if ui_raw else "", tool)
        own = proc in hit.get("process", []) or (is_browser and (on_domain(hit) if hit.get("domain") else True))
        if hit.get("record_names") and not variant and own:
            variant = title_label(raw_title if raw_title is not None else title, tool)
        if hit.get("record_names") is False:
            variant = ""
    # Explicit assignments (category, program, website) win; title keywords are the fallback.
    owner = (next((r for r in ctxs if tool in r.get("tool", [])), None)
             or next((r for r in ctxs if proc in r.get("process", [])), None) or in_ctx
             or next((r for r in ctxs if any(k in title for k in r.get("title", []))), None))
    context = owner["context"] if owner else cfg.get("default_context", "Unassigned")
    named = name_rule(cfg, tool, variant, "context") if hit else ""   # a window / chat name with its own context
    if named:
        context = named
    app = (proc or "-") if cfg.get("log_app_name", True) else ""
    return tool, context, app, variant


class ConfigSource:
    """Loads config.json and watches it for changes at runtime. Broken JSON = the last valid one stays."""

    def __init__(self, path=CONFIG_PATH, log=lambda m: None):
        self.path, self.log = path, log
        self.cfg = load_config(path)
        self.mtime = os.path.getmtime(path)

    def get(self):
        try:
            m = os.path.getmtime(self.path)
            if m != self.mtime:
                self.mtime = m
                self.cfg = load_config(self.path)
        except (OSError, ValueError) as e:
            self.log(f"cannot load config.json, keeping the last valid one: {e}")
        return self.cfg


# ───────────────────────── database ─────────────────────────
def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def parse(ts):
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S")


def open_db(path=DB_PATH):
    db = sqlite3.connect(path, timeout=15)
    db.execute("pragma journal_mode=WAL")
    db.executescript("""
    create table if not exists segments(
        id integer primary key,
        start_ts text not null,      -- local time, ISO
        end_ts text not null,
        kind text not null,          -- active | idle | off | untracked
        tool text not null default '',
        context text not null default '',
        app text not null default '',
        pushed integer not null default 0);   -- unused (left over from v1)
    create index if not exists segments_start on segments(start_ts);
    create table if not exists runs(             -- one row = one tracker run
        id integer primary key,
        started_ts text not null,
        last_tick_ts text not null,              -- heartbeat: the last moment the tracker measured
        tracker_version text not null);
    create table if not exists settings(         -- versions of rules and measurement parameters
        id integer primary key,
        first_seen_ts text not null,
        rules_hash text not null unique,
        rules_version text not null default '',
        tracker_version text not null,
        poll_seconds real not null,
        idle_minutes real not null,
        config_json text not null);
    create table if not exists corrections(      -- manual corrections; append-only, the original is never changed
        id integer primary key,
        segment_id integer not null,
        corrected_ts text not null,
        kind text not null,
        tool text not null,
        context text not null,
        note text not null default '',
        variant text);                           -- null = the variant is not corrected
    create index if not exists corrections_segment on corrections(segment_id);
    """)
    have = {r[1] for r in db.execute("pragma table_info(segments)")}
    for col in ("detail text not null default ''", "variant text not null default ''",
                "run_id integer", "settings_id integer"):
        if col.split()[0] not in have:
            db.execute(f"alter table segments add column {col}")
    if "variant" not in {r[1] for r in db.execute("pragma table_info(corrections)")}:
        db.execute("alter table corrections add column variant text")
    if "orig_variant" not in {r[1] for r in db.execute("pragma table_info(segments_effective)")}:
        db.execute("drop view if exists segments_effective")
    db.execute("""create view if not exists segments_effective as
        select s.id, s.start_ts, s.end_ts,
               coalesce(c.kind, s.kind) as kind, coalesce(c.tool, s.tool) as tool,
               coalesce(c.context, s.context) as context,
               coalesce(c.variant, s.variant) as variant, s.app, s.detail,
               s.kind as orig_kind, s.tool as orig_tool, s.context as orig_context,
               s.variant as orig_variant,
               (c.id is not null and (c.kind<>s.kind or c.tool<>s.tool or c.context<>s.context
                                      or coalesce(c.variant, s.variant)<>s.variant)) as corrected,
               coalesce(c.note, '') as correction_note, coalesce(c.corrected_ts, '') as corrected_ts,
               s.run_id, s.settings_id
        from segments s
        left join corrections c on c.id = (select max(id) from corrections where segment_id = s.id)""")
    db.commit()
    return db


# ───────────────────────── core ─────────────────────────
class Engine:
    """State machine over samples. Time, sampling and the event log are injected, so the whole
    behaviour (sleep, lock, restart, midnight) can be simulated in tests."""

    def __init__(self, db, config, sampler, power_events_fn, log=lambda m: None):
        self.db, self.config, self.sampler, self.power_events, self.log = db, config, sampler, power_events_fn, log
        self.cur = None            # {'id','key','start'} the currently open segment
        self.last_tick = None
        self.block_until = None    # clock jumped back -> nothing is written until then
        self.rewind_floor = None   # idle time is never back-dated before this moment
        self.anchor = None         # where the next segment starts when none is open (start, end of a gap)
        self.run_id = self.settings_id = self.settings_hash = None

    # --- writing segments ---
    def _insert(self, key, a, b):
        cur = self.db.execute(
            "insert into segments(start_ts,end_ts,kind,tool,context,app,variant,detail,run_id,settings_id) "
            "values(?,?,?,?,?,?,?,?,?,?)", (iso(a), iso(b), *key, self.run_id, self.settings_id))
        return {"id": cur.lastrowid, "key": key, "start": a}

    def _insert_span(self, key, a, b):
        """Inserts segment a-b split at midnights. Returns the last piece."""
        last = None
        while a < b:
            nxt = min(b, datetime.combine(a.date() + timedelta(days=1), dtime.min))
            last = self._insert(key, a, nxt)
            a = nxt
        return last or self._insert(key, b, b)

    def _close(self, end):
        if self.cur:
            end = max(end, self.cur["start"])
            self.db.execute("update segments set end_ts=? where id=?", (iso(end), self.cur["id"]))
            self.db.execute("delete from segments where id=? and start_ts>=end_ts", (self.cur["id"],))
        self.cur = None

    def _rewind(self, t):
        """Everything written in this run after time t is trimmed/removed (idle time takes its place)."""
        self.db.execute("delete from segments where run_id=? and start_ts>=?", (self.run_id, iso(t)))
        self.db.execute("update segments set end_ts=? where run_id=? and end_ts>?", (iso(t), self.run_id, iso(t)))
        self.cur = None

    def _write(self, key, now, begin=None):
        if self.cur and key == self.cur["key"]:
            if self.cur["start"].date() != now.date():       # crossing midnight -> new row
                midnight = datetime.combine(now.date(), dtime.min)
                self._close(midnight)
                self.cur = self._insert(key, midnight, now)
            else:
                self.db.execute("update segments set end_ts=? where id=?", (iso(now), self.cur["id"]))
            return
        b = min(max(begin or (now if self.cur else self.anchor or now), self.rewind_floor), now)
        self.anchor = None
        if b < now:
            self._rewind(b)
        else:
            self._close(now)
        self.cur = self._insert_span(key, b, now)

    # --- gaps in measurement ---
    def _fill_gap(self, a, b, default_detail):
        """Splits a sample-less period a-b into 'off' (per the Windows log) and 'untracked' (the rest)."""
        try:
            events = self.power_events(a, b)
        except Exception as e:  # log unavailable -> the whole period is honestly 'untracked'
            self.log(f"cannot read the event log: {e}")
            events = []
        spans, off, seen = [], None, False
        for ts, typ, label in sorted(events):
            ts = min(max(ts, a), b)
            if typ == "off":
                off = off or (ts, label)
            else:
                if off is None and not seen:   # wake-up with no sleep event in the window -> asleep since its start
                    off = (a, "shutdown" if label == "boot" else "sleep")
                if off:
                    spans.append((off[0], ts, off[1]))
                    off = None
            seen = True
        if off:
            spans.append((off[0], b, off[1]))
        pieces, t = [], a
        for s, e, label in spans:
            if e <= s or s < t:
                continue
            if (s - t).total_seconds() < ABSORB_SECONDS:
                s = t
            else:
                pieces.append(("untracked", t, s, default_detail))
            pieces.append(("off", s, e, label))
            t = e
        if pieces and (b - t).total_seconds() < ABSORB_SECONDS:
            pieces[-1] = (*pieces[-1][:2], b, pieces[-1][3])
        elif b > t:
            pieces.append(("untracked", t, b, default_detail))
        merged = []
        for p in pieces:                                   # merge adjacent pieces of the same state
            if merged and merged[-1][0] == p[0] and merged[-1][3] == p[3] and merged[-1][2] == p[1]:
                merged[-1] = (p[0], merged[-1][1], p[2], p[3])
            else:
                merged.append(p)
        pieces = merged
        for kind, s, e, detail in pieces:
            if e > s:
                self._insert_span((kind, "", "", "", "", detail), s, e)
        self.log(f"gap {iso(a)} -> {iso(b)}: " + ", ".join(f"{k}/{d} {int((e - s).total_seconds())}s" for k, s, e, d in pieces))

    # --- settings ---
    def _ensure_settings(self, cfg, now):
        h = rules_hash(cfg)
        if h == self.settings_hash:
            return False
        row = self.db.execute("select id from settings where rules_hash=?", (h,)).fetchone()
        if row:
            sid = row[0]
        else:
            sid = self.db.execute(
                "insert into settings(first_seen_ts,rules_hash,rules_version,tracker_version,poll_seconds,"
                "idle_minutes,config_json) values(?,?,?,?,?,?,?)",
                (iso(now), h, str(cfg.get("rules_version", "")), TRACKER_VERSION,
                 float(cfg.get("poll_seconds", 5)), float(cfg.get("idle_minutes", 5)),
                 json.dumps({k: cfg.get(k) for k in RULE_KEYS}, ensure_ascii=False, sort_keys=True))).lastrowid
        changed = self.settings_hash is not None
        self.settings_id, self.settings_hash = sid, h
        return changed

    # --- life cycle ---
    def start(self, now):
        cfg = self.config.get()
        self._ensure_settings(cfg, now)
        last = self.db.execute("select max(t) from (select max(last_tick_ts) t from runs "
                               "union all select max(end_ts) from segments)").fetchone()[0]
        self.run_id = self.db.execute("insert into runs(started_ts,last_tick_ts,tracker_version) values(?,?,?)",
                                      (iso(now), iso(now), TRACKER_VERSION)).lastrowid
        self.rewind_floor = self.anchor = now
        self.last_tick = now
        if last:
            last = parse(last)
            if now > last:
                self._fill_gap(last, now, "tracker_not_running")
            elif now < last:
                self.block_until = last
                self.log(f"clock is behind the last record ({iso(last)}); not writing until then")
        self.db.commit()
        self.log(f"start, run {self.run_id}, rules {self.settings_hash}, version {TRACKER_VERSION}")

    def step(self, now):
        cfg = self.config.get()
        poll = max(1.0, float(cfg.get("poll_seconds", 5)))
        if self.block_until:
            if now <= self.block_until:
                return "waiting (clock)"
            self.rewind_floor = self.anchor = self.block_until   # continue exactly from the last record
            self.block_until, self.last_tick = None, now
        if now < self.last_tick:                           # clock jumped back
            self._close(self.last_tick)
            self.block_until = self.last_tick
            self.db.commit()
            self.log(f"clock jumped back from {iso(self.last_tick)} to {iso(now)}")
            return "waiting (clock)"
        if (now - self.last_tick).total_seconds() > max(GAP_MIN_SECONDS, poll * 2.5):
            self._close(self.last_tick)                    # sleep / freeze: the gap is not counted into the segment
            self._fill_gap(self.last_tick, now, "no_samples")
            self.rewind_floor = self.anchor = now
        if self._ensure_settings(cfg, now):                # rules changed -> new segment with the new version
            self._close(now)
            self.log(f"rules changed -> {self.settings_hash}")

        s = self.sampler()
        limit = float(cfg.get("idle_minutes", 5)) * 60
        begin = None
        if s["locked"]:
            key, label = ("idle", "", "", "", "", "locked"), "locked"
        elif s["idle"] >= limit and s["proc"] not in cfg.get("never_idle_processes", []):
            key, label = ("idle", "", "", "", "", "no_input"), "idle"
            if not (self.cur and self.cur["key"][0] == "idle"):
                begin = now - timedelta(seconds=int(s["idle"]))   # idle time started at the last input
        else:
            tool, context, app, variant = classify(cfg, s["proc"], s["title"], s.get("ui"), s.get("addr"), s.get("raw_title"), s.get("ui_raw"))
            key = ("active", tool, context, app, variant, "")
            label = f"{tool}{'/' + variant if variant else ''} · {context} ({app})"
            if s["idle"] >= limit:                         # never_idle exemption: do not back-date over this time later
                self.rewind_floor = now
        self._write(key, now, begin)
        self.last_tick = now
        self.db.execute("update runs set last_tick_ts=? where id=?", (iso(now), self.run_id))
        self.db.commit()
        return label


# ───────────────────────── run ─────────────────────────
def make_logger(path=LOG_PATH, echo=False):
    def log(msg):
        line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
        try:
            if os.path.exists(path) and os.path.getsize(path) > 1_000_000:
                os.replace(path, path + ".1")
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
        if echo:
            print(line)
    return log


def main():
    kernel32.CreateMutexW(None, False, "Local\\TimeprintTracker")
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        print("Tracker is already running.")
        return
    verbose = sys.stdout is not None and sys.stdout.isatty()
    if verbose:
        sys.stdout.reconfigure(errors="replace")
    log = make_logger(echo=verbose)
    ensure_config()
    config = ConfigSource(log=log)
    eng = Engine(open_db(), config, sample, power_events, log)
    eng.start(datetime.now().replace(microsecond=0))
    icon = None
    if config.cfg.get("tray_icon", True):
        try:
            import tray
            icon = tray.TrayIcon(BASE, log)
            icon.start()
            if config.cfg.get("report_port", 47821):
                import webui
                icon.report_url = webui.start(int(config.cfg.get("report_port", 47821)), log)
        except Exception as e:                             # measuring continues without the icon
            log(f"tray icon not available: {e}")
            icon = None
    last_error = 0.0
    next_summary = 0.0
    try:
        while True:
            try:
                label = eng.step(datetime.now().replace(microsecond=0))
                every = float(config.cfg.get("summary_export_minutes", 0) or 0)
                if every > 0 and time.time() >= next_summary:      # opt-in: daily totals for a local bot
                    next_summary = time.time() + every * 60
                    try:
                        import tools
                        tools.write_summary(eng.db)
                    except Exception as e:
                        log(f"summary export failed: {e}")
                if verbose:
                    print(f"{datetime.now():%H:%M:%S}  {label}")
                if icon:
                    icon.set_status("running · " + label)
            except Exception:
                if time.time() - last_error > 60:          # an error never stops the tracker; logged at most once a minute
                    last_error = time.time()
                    log("ERROR:\n" + traceback.format_exc())
                eng.cur = None                             # the open segment may have been in an uncommitted transaction
                try:
                    eng.db.rollback()
                except sqlite3.Error:
                    pass
            poll = max(1.0, float(config.cfg.get("poll_seconds", 5)))
            if icon:
                if icon.quit_event.wait(poll):
                    log("stopped from the tray icon")
                    break
            else:
                time.sleep(poll)
    except KeyboardInterrupt:
        log("stopped (Ctrl+C)")
        if icon:
            icon.stop()
            time.sleep(0.3)


if __name__ == "__main__":
    main()
