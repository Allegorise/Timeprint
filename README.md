# Timeprint

A personal view of where your computer time goes. Timeprint is a small Windows program that
quietly measures how much time you spend in each program and on each website, and shows it to
you as a page with charts. It is built for you alone: no team, no boss, no account, no cloud.

![Day overview by category](docs/screenshots/1-overview-by-category.png)

- **Your data never leaves your computer.** Records are kept in one local file and the program
  sends nothing anywhere. There is no account, no login and no third-party server.
- **It stores only time and labels**: which program or website was active, from when to when,
  and where it belongs. No keystrokes, no screenshots, no window or conversation content, no
  page addresses.
- **An icon next to the clock.** It runs in the background; hover to see what is being measured,
  right-click to open the report or stop tracking.
- **The report is a page in your browser**, served from your own computer, so it works offline
  and nobody else can reach it.
- **Three sections**: *Day* (one day in detail), *Trends* (a week, a month or everything:
  active time per day and the hours you are usually active) and *Rules*.
- **Click to highlight**: click a row in any card, a name in a chart legend or a lane of the
  timeline, and that part stays in colour in every chart while the rest turns grey (as in BI
  tools); the hourly and daily charts then show its minutes. Click again or press Esc to clear.
- **What you worked on vs. what you worked with**: a category opens into its tools, and a
  single chat or window can have its own category - an AI chat about social media counts as
  Social Media and still as time with AI. Tick which tools are "AI tools" in Rules; the card
  "With AI / without AI" and the switch "Mark work with AI" (fine stripes in every chart) show
  how much of each category, tool or context was done with AI.
- **A view that adapts to you**: order names by largest share or A-Z, hide everything under
  1 % (it is folded into one grey item, so totals stay complete), fold cards and drag them by
  their title into the order you like, switch between light and dark.
- **Category -> Tool -> Context, set up your way** right in the report: rename tools, give them
  categories, assign websites one by one or several at once. Changes also apply to time already
  recorded.

| | |
|---|---|
| ![Timeline](docs/screenshots/2-timeline-by-tool.png) | ![Time by tool, context and AI agent](docs/screenshots/3-time-by-tool-context-agent.png) |
| ![Categories and rules](docs/screenshots/5-categories-and-rules.png) | ![Websites to classify](docs/screenshots/6-websites-to-classify.png) |

![Trends](docs/screenshots/7-trends.png)

![Dark mode](docs/screenshots/8-dark-mode.png)

Window and chat names can get their own category and context:

![Window and chat names](docs/screenshots/9-window-and-chat-names.png)

The screenshots show made-up data; `demo-report.html` is the same demo as a page you can open.

## Using the report

- **Day / Trends / Rules** at the top switch the section. In Trends pick Week, Month or All and
  step with the arrows; click a day's column to open that day.
- **By tool / By category / By context** and **Largest / A-Z** above a chart change how it is
  split and ordered; the lists below follow the same order.
- **Hide items under 1 %** (top right) applies to every chart and list of the section.
- **Cards**: click a title to fold a card, drag the title bar onto another card to move it. The
  half-width cards arrange themselves into two columns of similar height.
- **The round button** in the header switches light and dark; until you use it the report
  follows the system setting.

All of these choices are remembered in your browser.

## Getting started

Needs Windows and Python 3.11 or newer (standard library only, nothing to install).

1. Download or clone this folder.
2. Double-click `start-tracker.bat`. On the first start your own `config.json` is created from
   `config.example.json`; it holds your rules and is not part of the repository.
3. Right-click the blue dot next to the clock -> Open report.
4. Optional: `install-autostart.bat` starts the tracker after you sign in to Windows.

## Controls

| File | What it does |
|---|---|
| `start-tracker.bat` | starts measuring in the background (single instance; also starts automatically after signing in to Windows) |
| tray icon | blue dot next to the clock = tracker is running; click for Open report (live page, always fresh) / Open tracker folder / Quit tracker (disable with `"tray_icon": false`) |
| `report.bat` | generates `report.html` with the charts and opens it |
| `export.bat` | saves the original intervals to `exports/` as CSV + JSON |
| `fix.bat` | wizard for manually correcting a segment's classification |
| `check.bat` | data quality check (overlaps, gaps, daily totals) |
| `python tests.py` | simulation tests of the core |

## What is stored and what is not

Stored: start, end, state, tool, context, program name (`chrome`; can be turned off with
`log_app_name`), run number and rules version.
Not stored: keystrokes, content, screenshots, and window titles (read in memory only and matched
against the keywords in `config.json`) - with one opt-in exception, see "Conversation names". From Windows only the *time* of the last input and the
*time and type* of sleep/boot events in the System log are read.

Individual GrokBots: the window title is always "Grok Bot", so the tracker (only while Grok Bot
is in the foreground) reads the name of a single window element - the conversation heading
(`variant_from_ui` in `config.json`). The text read is not stored; it is matched against the
`variants` list and only the name from the config (or "Other bot") goes into the `variant`
column. Messages and everything else in the window are not read. To turn it off, delete the
`variant_from_ui` line. The app sometimes drops the heading while the chat stays open; the
tracker then keeps the last name it read in that window (in memory only) until another
heading appears.

## Conversation names (opt-in)

A tool rule with `"variant_from_title": true` (set for ChatGPT and Claude) stores the name of its browser
tab in the `variant` column, so the report can show time per conversation ("Time by
Conversation"). This is the only case where text from a window title is stored. It applies only
when the address bar confirms the tab is on that tool's own `domain`; the browser name, unread
counter and tool name are cut off and the rest is limited to 80 characters. The conversation's
content and address are never read. A new chat has no name until the site gives it one.
Conversation names can be personal: check the card before sharing a report or an export. To
turn it off, delete the `variant_from_title` line; names already stored stay in `activity.db`.

**Any tool can record names.** In the live report, Rules -> Tools has a "Window / tab names"
switch for every tool (`"record_names": true` on the tool rule). On, the tool stores the name
of its browser tab (on its own website) or of its program window, cleaned the same way; an
e-mail address in the name is cut out. Off (`false`) stores no name at all for that tool. It
is off for everything you have not switched on, and it only applies from that moment on.

**Names can have their own category and context.** The card "Window and chat names" in Rules
lists every recorded name with its time. Give one name its own category and/or context, or
add a rule by text ("every Excel window containing *invoice* -> Finance"); a rule for a whole
name wins over a text rule, and a name without a rule follows its tool. The rules are the
`"names"` list in `config.json`. A category applies to the whole history at once; a context
also re-labels the recorded time through the corrections log.

A desktop app has no tab name, so `"variant_from_ui_title": "<AutomationId>"` (set for Claude,
element `RootWebArea`) reads the name of that single window element - the page title, e.g.
"My session - Claude Code" - while the app is in the foreground, and stores it the same way.
Messages and the rest of the window are not read.

## Summary file for a local bot (opt-in)

With `"summary_export_minutes": 15` in `config.json` the tracker rewrites one file with a fixed
name, `exports/timeprint-latest.csv`, every 15 minutes (`python tools.py export --summary` does
it once by hand). It holds daily totals, corrections applied: `date, kind, category, tool, context,
conversation, app, seconds, minutes`. `conversation` is the stored chat or bot name; the names
of unclassified websites (tool `Other`) are left out. The file stays on this computer, but
whatever program reads it (e.g. a bot that calls an online model) may send its content on, so
turn this on only for a reader you trust. Remove the line (or set 0) to turn it off.

## Websites in the browser

In Chromium browsers the tracker reads the address bar (one element, class
`browser_address_class`) and keeps only the host name in memory. If it equals or is a subdomain
of a `domain` listed for a tool in `config.json`, the segment gets that tool's name (Gmail,
LinkedIn, X, Supabase, Vercel, GitHub, ...). The host name itself is never stored; sites that
are not on the list stay "Other". Program name and domain win over title keywords, which are
only the fallback. To turn it off, delete the `browser_address_class` line.

Discovery mode (`"discover_domains": true`): for websites that no rule covers, the host name
(e.g. `docs.example.com`, never the path or the title) is stored in the `variant` column so
you can see what is hiding in "Other". Open the report from the tray icon and use the card
"Websites to classify" in the "Rules" section to give a website a category and a context; this adds a
rule to `config.json` and re-labels the already recorded time through the corrections log.
The same card turns discovery off and erases the stored website names (do this before sharing
exports).

The live report is served by the tracker on `http://127.0.0.1:47821/` (`report_port`; set it
to `0` to disable). It listens on this computer only, refuses requests with a foreign Host
header, and every change needs a random token that only the served page knows.

## How the context (e.g. Work / Client work / Personal) is decided

The first of these that applies decides, using the rules in `contexts` in `config.json`:

1. the tool (category) is listed in a context's `tool` (e.g. GitHub and VS Code -> Work),
2. the program name is listed in a context's `process`,
3. the website is listed in a context's `domain` (a website put straight into a context,
   with no category; its name is then not stored even in discovery mode),
4. the window title contains one of a context's `title` keywords (fallback only).

## Changing categories in the report

The live report (tray icon -> Open report) has a "Rules" section with the card "Categories and rules". The
levels are Category -> Tool -> Context, e.g. Communication -> Gmail -> Work.

- **Tools** - rename a tool, give it a category (`"category"` on the tool rule; optional) or
  move it, with everything in it, to another context.
- **Programs and websites** - every program and website from the rules, plus programs seen
  in "Other". The tool is optional: an existing tool brings its own category and context; a
  new tool name creates the tool with the category and context you pick; with no tool, pick
  the context directly ("Unassigned" = not assigned). A tool left with no rule disappears.

Each save rewrites `config.json`. Renames and moves also re-label the already recorded time
through the corrections log, so the original classification is kept. The category is not
stored in the database: it is looked up from the current rules when a report or the summary
file is made, so changing it applies to the whole history at once ("Time by Category").

If nothing matches, the context is `default_context` ("Unassigned"). The classification is
therefore only as good as the keywords; use `fix.bat` to correct individual segments.

## States (`kind` / `detail`)

| kind | detail | meaning |
|---|---|---|
| `active` | - | working in a window |
| `idle` | `no_input` | tracker runs, >= `idle_minutes` without keyboard or mouse (back-dated to the last input) |
| `idle` | `locked` | screen locked (from the moment of locking) |
| `off` | `standby` / `sleep` / `shutdown` | computer sleeps, hibernates or is shut down (per the Windows log) |
| `untracked` | `tracker_not_running` | computer was on, tracker was not |
| `untracked` | `no_samples` | tracker ran but did not sample and Windows reports no sleep (freeze) |

Every second since the first record belongs to exactly one segment; segments do not overlap
and are split at midnight. `check.bat` verifies this.

## Method and known limitations

- Sampling every `poll_seconds` (5 s). A state change has a resolution of one sample; the
  interval between two samples is attributed to the previous state.
- A pause between samples longer than 2.5 samples (12.5 s) is not counted into any work
  segment; it is split into `off` and `untracked`. An edge shorter than 60 s next to a sleep
  span is merged into the sleep. A sleep shorter than about 12 s is not detected.
- Modern standby (S0): while Windows lets the tracker run with the screen off, `idle` is
  recorded; once the process is suspended, `off/standby`.
- Programs in `never_idle_processes` (Teams, Zoom) count as active even without input.
- The `settings` table keeps, for every rules version: fingerprint (`rules_hash`), manual label
  (`rules_version` from `config.json`), tracker version, sampling interval, idle threshold and
  a copy of the rules. Every segment points to its version (`settings_id`). Changing
  `config.json` at runtime creates a new version and a new segment.
- Manual corrections live in the `corrections` table (append-only). Original values in
  `segments` are never overwritten; the `segments_effective` view and the export return both
  (`orig_*`).
- Times are in local computer time; the export also adds UTC.

## License

MIT, see `LICENSE`.
