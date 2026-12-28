"""status-board 2.0: the page, rendered from a derived fold (board.derive).

One static, self-contained HTML page: no external requests, light and dark themes from one token
table, folds remembered per viewer, #p7 and #p7-t6 anchors that open their folds. Everything on it
is computed from events; the one-line summary is the only typed text.
"""

from __future__ import annotations

import datetime
import html
import json

import board as bd

LIGHT = {
    "bg": "#F4F6F3", "surface": "#FFFFFF", "ink": "#17201D", "muted": "#58645F",
    "rule": "#D7DDD8", "accent": "#1C5C64", "code-bg": "#E7ECE9",
    "done": "#2D7A4D", "done-bg": "#DCEFE3", "running": "#9A5B12", "running-bg": "#F6E7CF",
    "blocked": "#A63D2F", "blocked-bg": "#F7DEDA", "ready": "#1F6F8B", "ready-bg": "#D9ECF2",
    "todo": "#6A7571", "todo-bg": "#E8ECEA", "implement": "#2A6FBB", "review": "#D1477A",
    "owner": "#7A4FC9",
}
DARK = {
    "bg": "#111614", "surface": "#19201D", "ink": "#E2E8E5", "muted": "#98A39E",
    "rule": "#2B3431", "accent": "#72B4BB", "code-bg": "#222A27",
    "done": "#7FC89C", "done-bg": "#1D3327", "running": "#E3AE62", "running-bg": "#3A2C17",
    "blocked": "#F0907F", "blocked-bg": "#3D1F1A", "ready": "#6CC3DD", "ready-bg": "#173039",
    "todo": "#97A29D", "todo-bg": "#252D2A", "implement": "#4F8FD6", "review": "#DB5F94",
    "owner": "#B79AF0",
}


def tokens(palette: dict[str, str], indent: str) -> str:
    return "\n".join(f"{indent}--{name}:{value};" for name, value in palette.items())


# One palette per theme, emitted three times, so the two dark blocks cannot drift apart.
THEME = f""":root {{
{tokens(LIGHT, '  ')}
  --font-body:"Public Sans", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  --font-mono:"JetBrains Mono", ui-monospace, "Cascadia Mono", Consolas, monospace;
}}
@media (prefers-color-scheme: dark) {{ :root:not([data-theme="light"]) {{
  color-scheme:dark;
{tokens(DARK, '  ')}
}} }}
:root[data-theme="dark"] {{
  color-scheme:dark;
{tokens(DARK, '  ')}
}}
"""

LAYOUT = """* { box-sizing:border-box; }
body { background:var(--bg); color:var(--ink); font-family:var(--font-body); font-size:16px; line-height:1.55; margin:0;
  padding-inline:max(16px, env(safe-area-inset-left,0px)) max(16px, env(safe-area-inset-right,0px));
  padding-block:max(16px, env(safe-area-inset-top,0px)) max(48px, env(safe-area-inset-bottom,0px)); }
.page { max-width:58rem; margin-inline:auto; display:grid; gap:22px; min-width:0; }
a { color:var(--accent); text-underline-offset:2px; }
code { font-family:var(--font-mono); font-size:.85em; background:var(--code-bg); padding:0 .25em; border-radius:4px; overflow-wrap:anywhere; }
.pid { font-family:var(--font-mono); font-weight:600; color:var(--accent); font-size:.9em; }
h2, h3, h4 { margin:0; }
h2 { font-size:.75rem; font-weight:700; letter-spacing:.08em; text-transform:uppercase; color:var(--muted); }
.eyebrow { margin:0; font-size:.75rem; font-weight:600; letter-spacing:.08em; text-transform:uppercase; color:var(--accent); }
h1 { font-size:1.6rem; line-height:1.2; margin:4px 0 0; font-weight:700; text-wrap:balance; }
.lede { margin:6px 0 0; color:var(--muted); max-width:65ch; text-wrap:pretty; }
.stats { display:grid; grid-template-columns:repeat(auto-fit, minmax(8.4rem, 1fr)); gap:8px; margin-top:14px; }
.stat { background:var(--surface); border:1px solid var(--rule); border-radius:10px; padding:10px 12px; min-width:0; }
.stat b { display:block; font-size:.68rem; font-weight:600; letter-spacing:.08em; text-transform:uppercase; color:var(--muted); }
.stat .v { font-size:1.35rem; font-weight:700; font-variant-numeric:tabular-nums; line-height:1.25; }
.stat .v.sm { font-size:1rem; }
.stat .v small { font-size:.8rem; font-weight:500; color:var(--muted); }
.stat .s { font-size:.78rem; color:var(--muted); }
.bigbar { height:5px; border-radius:3px; background:var(--todo-bg); margin-top:6px; overflow:hidden; box-shadow:inset 0 0 0 1px var(--rule); }
.bigbar i { display:block; height:100%; background:var(--done); }
.pills { display:flex; gap:6px; flex-wrap:wrap; margin-top:3px; }
.pill { font-size:.78rem; font-weight:600; font-variant-numeric:tabular-nums; padding:0 7px; border-radius:99px; }
.pill.r { background:var(--running-bg); color:var(--running); } .pill.b { background:var(--blocked-bg); color:var(--blocked); } .pill.y { background:var(--ready-bg); color:var(--ready); }
.fresh { color:var(--done); font-weight:600; } .stale { color:var(--running); font-weight:600; }
.callout { background:var(--surface); border:1px solid var(--rule); border-left:4px solid var(--owner); border-radius:10px; padding:10px 14px; }
.callout ul, .now ul { margin:6px 0 0; padding:0; list-style:none; display:grid; gap:4px; }
.callout li, .now li { font-size:.92rem; overflow-wrap:anywhere; }
.callout li .h { color:var(--muted); font-size:.82rem; }
.now li { display:grid; grid-template-columns:3.4rem minmax(0,1fr) auto; gap:8px; align-items:baseline; }
.ago { font-size:.78rem; color:var(--muted); white-space:nowrap; font-variant-numeric:tabular-nums; }
.ago.warn { color:var(--running); font-weight:600; }
.group > h3, .group > summary h3 { font-size:.75rem; font-weight:700; letter-spacing:.08em; text-transform:uppercase; color:var(--muted); margin:0 0 6px; }
.gc { font-variant-numeric:tabular-nums; color:var(--ink); }
.rows { display:grid; gap:6px; }
details.landed-group > summary { list-style:none; cursor:pointer; display:flex; flex-wrap:wrap; gap:4px 10px; align-items:baseline; padding:4px 0; }
details.landed-group > summary::-webkit-details-marker { display:none; }
details.landed-group > summary h3 { margin:0; }
details.landed-group > summary h3::before, .phase > summary .nm::before, details.fold > summary h2::before {
  content:""; display:inline-block; width:.42em; height:.42em; margin:0 .55em .12em .1em; border:solid var(--muted); border-width:0 2px 2px 0; transform:rotate(-45deg); transition:transform .15s; }
details[open].landed-group > summary h3::before, .phase[open] > summary .nm::before, details.fold[open] > summary h2::before { transform:rotate(45deg); }
.gsum { font-family:var(--font-mono); font-size:.78rem; color:var(--done); overflow-wrap:anywhere; }
.phase { background:var(--surface); border:1px solid var(--rule); border-radius:10px; min-width:0; scroll-margin-top:12px; }
.phase.running { border-color:color-mix(in srgb, var(--running) 45%, var(--rule)); }
.phase.blocked { border-color:color-mix(in srgb, var(--blocked) 50%, var(--rule)); }
.phase.ready { border-color:color-mix(in srgb, var(--ready) 55%, var(--rule)); }
.phase.dropped .nm { text-decoration:line-through; color:var(--muted); }
.phase:target { outline:2px solid var(--accent); outline-offset:1px; }
.phase > summary { list-style:none; cursor:pointer; border-radius:10px; padding:9px 12px; display:grid; gap:2px 14px; align-items:baseline;
  grid-template-columns:minmax(0,1fr) 11.5rem 3.6rem 6.2rem; grid-template-areas:"nm mt tm age" "sub sub pr pr"; }
.phase > summary::-webkit-details-marker { display:none; }
.phase > summary:focus-visible { outline:2px solid var(--accent); outline-offset:-2px; }
.nm { grid-area:nm; font-weight:700; font-size:.97rem; line-height:1.35; min-width:0; overflow-wrap:anywhere; }
.mt { grid-area:mt; display:flex; align-items:center; gap:8px; min-width:0; }
.cnt { font-size:.82rem; color:var(--muted); font-variant-numeric:tabular-nums; white-space:nowrap; }
.tm { grid-area:tm; font-size:.85rem; font-variant-numeric:tabular-nums; text-align:right; white-space:nowrap; }
.phase .age { grid-area:age; text-align:right; }
.sub { grid-area:sub; font-size:.85rem; color:var(--muted); min-width:0; overflow-wrap:anywhere; }
.sub.r { color:var(--running); } .sub.b { color:var(--blocked); font-weight:600; } .sub.y { color:var(--ready); font-weight:600; }
.sub .ext { font-family:var(--font-mono); font-size:.92em; }
.eta { font-size:.75rem; border:1px solid currentColor; border-radius:99px; padding:0 6px; margin-left:4px; white-space:nowrap; }
.eta.over { color:var(--blocked); }
.pr { grid-area:pr; font-family:var(--font-mono); font-size:.78rem; color:var(--muted); text-align:right; white-space:nowrap; }
.meter { flex:1 1 auto; display:grid; grid-template-columns:repeat(var(--n), minmax(0,1fr)); gap:1.5px; height:6px; min-width:3rem; }
.meter.none { height:0; }
.meter i { border-radius:1px; background:var(--todo-bg); box-shadow:inset 0 0 0 1px var(--rule); }
.meter i.d { background:var(--done); box-shadow:none; } .meter i.r { background:var(--running); box-shadow:none; }
.meter i.b { background:var(--blocked); box-shadow:none; } .meter i.y { background:none; box-shadow:inset 0 0 0 1.5px var(--ready); }
.meter.full { display:block; border-radius:3px; background:var(--done); }
.badge { display:inline-block; white-space:nowrap; font-size:.64rem; font-weight:700; line-height:1.5; letter-spacing:.05em; text-transform:uppercase; padding:0 .45rem; border-radius:999px; border:1px solid currentColor; vertical-align:.12em; margin-left:4px; }
.badge.running { color:var(--running); } .badge.blocked { color:var(--blocked); } .badge.ready { color:var(--ready); }
.badge.waiting, .badge.queued, .badge.dropped, .badge.parked { color:var(--todo); } .badge.landed { color:var(--done); }
.badge.top { color:var(--blocked); }
.pbody { border-top:1px solid var(--rule); padding:8px 12px 12px; min-width:0; display:grid; gap:8px; }
.hint { margin:0; font-size:.82rem; color:var(--muted); font-style:italic; }
.goal { margin:0; font-size:.9rem; color:var(--muted); max-width:70ch; }
.graph p { margin:2px 0; font-size:.85rem; display:flex; flex-wrap:wrap; gap:4px 6px; align-items:baseline; }
.graph b { font-size:.68rem; letter-spacing:.08em; text-transform:uppercase; color:var(--muted); min-width:5.2rem; }
.chip { font-size:.78rem; border:1px solid var(--rule); border-radius:6px; padding:0 6px; text-decoration:none; font-family:var(--font-mono); }
.chip.ok { color:var(--done); border-color:color-mix(in srgb, var(--done) 40%, var(--rule)); }
.chip.blk { color:var(--blocked); border-color:color-mix(in srgb, var(--blocked) 40%, var(--rule)); }
.kv { display:flex; flex-wrap:wrap; gap:4px 18px; margin:0; font-size:.82rem; }
.kv div { display:flex; gap:6px; } .kv dt { color:var(--muted); } .kv dd { margin:0; font-weight:600; font-variant-numeric:tabular-nums; }
ol.tasks { list-style:none; margin:0; padding:0; display:grid; gap:2px; }
ol.tasks li { display:grid; grid-template-columns:3.2rem minmax(0,1fr) auto; gap:.6rem; padding:5px 4px; border-radius:6px; align-items:baseline; }
ol.tasks li.earlier { display:block; font-size:.85rem; color:var(--done); padding:5px 4px; }
ol.tasks li.earlier details.closed > summary { cursor:pointer; }
ol.tasks li.lt.done .tn::before { content:"✓ "; } ol.tasks li.lt.dropped .tn::before { content:"✕ "; } ol.tasks li.lt.queued .tn::before { content:"○ "; } ol.tasks li.lt.ready .tn::before { content:"○ "; }
ol.tasks li.earlier details.closed > ol.tasks { margin-top:4px; color:var(--ink); font-size:1rem; }
ol.tasks li.running { background:var(--running-bg); } ol.tasks li.blocked { background:var(--blocked-bg); }
ol.tasks li:target { outline:2px solid var(--accent); }
.tn { font-family:var(--font-mono); font-size:.8rem; font-variant-numeric:tabular-nums; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.mark { display:inline-block; width:1.1em; color:var(--todo); font-family:var(--font-body); }
li.done .mark { color:var(--done); } li.running .mark { color:var(--running); } li.blocked .mark { color:var(--blocked); } li.ready .mark { color:var(--ready); }
li.dropped .tt { text-decoration:line-through; color:var(--muted); }
.tt { font-size:.9rem; line-height:1.4; min-width:0; overflow-wrap:anywhere; }
.tr { font-size:.78rem; color:var(--muted); white-space:nowrap; font-variant-numeric:tabular-nums; text-align:right; }
li.running .tr { color:var(--running); font-weight:600; } li.blocked .tr { color:var(--blocked); font-weight:600; } li.ready .tr { color:var(--ready); }
.tnote { display:block; font-size:.8rem; color:var(--blocked); margin-top:2px; }
.tag { font-size:.68rem; color:var(--muted); border:1px dashed var(--rule); border-radius:4px; padding:0 4px; margin-left:4px; }
ol.steps { list-style:none; margin:6px 0 0; padding:0; display:grid; gap:3px; font-size:.8rem; }
ol.steps li { display:grid; grid-template-columns:.7rem 5.6rem minmax(0,1fr); gap:6px; align-items:baseline; padding:0; background:none; }
ol.steps li.now { font-weight:600; }
.st { color:var(--muted); } ol.steps li.now .st { color:var(--running); }
.sk { width:.6rem; height:.6rem; border-radius:2px; display:inline-block; background:var(--implement); }
.sk.review { background:var(--review); } .sk.fix { background:var(--review); opacity:.6; } .sk.gate, .sk.ci, .sk.merge { background:var(--done); }
.strip { position:relative; height:14px; border-radius:4px; background:var(--todo-bg); overflow:hidden; }
.strip .seg { position:absolute; top:2px; bottom:2px; background:var(--done); border-radius:1px; }
.strip .seg.run { background:var(--running); } .strip .seg.blk { background:repeating-linear-gradient(135deg, var(--blocked) 0 3px, transparent 3px 7px); opacity:.7; }
.seg.idle { background:repeating-linear-gradient(135deg, var(--muted) 0 2px, transparent 2px 5px) !important; opacity:.65; }
.seg.est { opacity:.6; outline:1px dashed var(--ink); outline-offset:-1px; }
.axis { display:flex; justify-content:space-between; font-size:.7rem; color:var(--muted); margin:-4px 0 0; font-family:var(--font-mono); }
.pbody h4 { font-size:.68rem; letter-spacing:.08em; text-transform:uppercase; color:var(--muted); }
ul.notes { margin:0; padding:0; list-style:none; display:grid; gap:4px; font-size:.85rem; overflow-wrap:anywhere; }
ul.notes time { font-family:var(--font-mono); font-size:.78rem; color:var(--muted); margin-right:6px; }
ul.notes li.old { opacity:.55; }
.side { background:var(--surface); border:1px solid var(--rule); border-radius:10px; padding:8px 12px; }
.side ul { list-style:none; margin:0; padding:0; display:grid; gap:2px; font-size:.86rem; }
.side li { display:flex; gap:8px; align-items:baseline; flex-wrap:wrap; } .side li .pr { margin-left:auto; }
.side li .mark { width:auto; }
.tl { background:var(--surface); border:1px solid var(--rule); border-radius:10px; padding:10px 12px; display:grid; gap:4px; min-width:0; }
.tl-row { display:grid; grid-template-columns:minmax(0, 13rem) 3rem minmax(0,1fr); gap:8px; align-items:center; min-height:18px; }
.tl-name { font-size:.8rem; color:var(--ink); text-decoration:none; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.tl-time { font-size:.75rem; color:var(--muted); text-align:right; font-variant-numeric:tabular-nums; }
.tl-track { position:relative; height:12px; background:linear-gradient(to right, var(--rule) 1px, transparent 1px) 0 0 / 20% 100%; border-radius:2px; }
.tl-track .seg { position:absolute; top:1px; bottom:1px; border-radius:2px; background:var(--done); }
.tl-track .seg.running { background:var(--running); } .tl-track .seg.blocked { background:var(--blocked); opacity:.75; }
.tl-track .seg.ready { background:var(--ready); } .tl-track .seg.waiting, .tl-track .seg.queued { background:var(--todo); }
.land { position:absolute; top:50%; width:8px; height:8px; margin:-4px 0 0 -4px; transform:rotate(45deg); background:var(--surface); border:2px solid var(--done); }
.nowline { position:absolute; right:0; top:-2px; bottom:-2px; width:2px; background:var(--accent); }
.axis-row .tl-track { background:none; height:16px; }
.tick { position:absolute; font-size:.68rem; color:var(--muted); font-family:var(--font-mono); transform:translateX(-50%); white-space:nowrap; }
.legend { display:flex; flex-wrap:wrap; gap:4px 14px; font-size:.75rem; color:var(--muted); margin:4px 0 0; padding:0; list-style:none; }
.legend li { display:flex; gap:5px; align-items:center; }
.sw { width:12px; height:8px; border-radius:2px; display:inline-block; position:relative; }
details.fold { background:var(--surface); border:1px solid var(--rule); border-radius:10px; }
details.fold > summary { list-style:none; cursor:pointer; padding:10px 12px; display:flex; flex-wrap:wrap; gap:4px 10px; align-items:baseline; }
details.fold > summary::-webkit-details-marker { display:none; }
details.fold > summary .fs { font-size:.85rem; color:var(--muted); }
.fold-body { border-top:1px solid var(--rule); padding:8px 12px 12px; }
ul.entries { list-style:none; margin:0; padding:0; display:grid; gap:6px; font-size:.88rem; }
ul.entries li { display:grid; grid-template-columns:6.6rem minmax(0,1fr); gap:8px; overflow-wrap:anywhere; }
ul.entries time { font-family:var(--font-mono); font-size:.76rem; color:var(--muted); padding-top:2px; }
.by { font-size:.68rem; font-weight:700; letter-spacing:.05em; text-transform:uppercase; color:var(--accent); margin-right:4px; }
.more { font-size:.85rem; color:var(--muted); margin-top:6px; }
.more > summary { cursor:pointer; }
.more > ul { margin-top:6px; }
.more-note { margin-top:6px; }
.fid { font-family:var(--font-mono); font-size:.76rem; color:var(--accent); }
footer { font-size:.78rem; color:var(--muted); border-top:1px solid var(--rule); padding-top:10px; display:grid; gap:4px; }
footer p { margin:0; }
footer dl { margin:0; display:grid; grid-template-columns:max-content minmax(0,1fr); gap:2px 10px; }
footer dt { font-weight:600; }
footer dd { margin:0; }
@media (max-width: 640px) {
  .phase > summary { grid-template-columns:minmax(0,1fr) auto auto; grid-template-areas:"nm nm age" "mt mt tm" "sub sub pr"; padding:9px 10px; gap:3px 10px; }
  .stat .v { font-size:1.15rem; }
  .tl-row { grid-template-columns:4.2rem 2.6rem minmax(0,1fr); } .tl-name { font-size:.72rem; } .tl-name .nmtxt { display:none; }
  .now li { grid-template-columns:2.8rem minmax(0,1fr); } .now li .ago { grid-column:2; }
  ol.tasks li { grid-template-columns:2.6rem minmax(0,1fr); } ol.tasks li .tr { grid-column:2; text-align:left; }
  ol.steps li { grid-template-columns:.7rem minmax(0,1fr); } ol.steps li .st { grid-column:2; }
  ul.entries li { grid-template-columns:minmax(0,1fr); gap:0; }
}
@media (prefers-reduced-motion: reduce) { * { transition:none !important; } }
"""

# Folds come back as the viewer left them, keyed by the board and the fold's id; a link's #fragment
# opens its folds; "rendered … ago" ages live on the viewer's clock, amber past the silence limit.
# Storage may throw (private windows, previews): the page then keeps its defaults.
SCRIPT = """<script>
(function () {
  var prefix = 'status-board:' + %s + ':';
  document.querySelectorAll('details[id]').forEach(function (fold) {
    var key = prefix + fold.id, saved = null;
    try { saved = localStorage.getItem(key); } catch (e) { saved = null; }
    if (saved === 'open') fold.open = true;
    if (saved === 'closed') fold.open = false;
    fold.addEventListener('toggle', function () {
      try { localStorage.setItem(key, fold.open ? 'open' : 'closed'); } catch (e) {}
    });
  });
  function reveal() {
    var target = location.hash && document.getElementById(location.hash.slice(1));
    if (!target) return;
    for (var e = target; e; e = e.parentElement) if (e.tagName === 'DETAILS') e.open = true;
    target.scrollIntoView({block: 'start'});
  }
  window.addEventListener('hashchange', reveal);
  reveal();
  var rendered = document.querySelector('[data-rendered]');
  if (rendered) {
    var at = Date.parse(rendered.getAttribute('data-rendered')), limit = %d * 60000;
    var age = Date.now() - at;
    if (age > 60000 && age < 365 * 864e5) {
      var m = Math.floor(age / 60000), h = Math.floor(m / 60);
      rendered.textContent = 'page rendered ' + (h ? h + ' h ' + (m %% 60) + ' m' : m + ' m') + ' ago';
      rendered.className = age > limit ? 'stale' : 'fresh';
    }
  }
})();
</script>"""

GROUPS = (("running", "Running", ("running",)), ("blocked", "Blocked", ("blocked",)),
          ("ready", "Ready", ("ready",)), ("parked", "Parked", ("parked",)), ("next", "Up next", ("waiting", "queued")))
MARKS = {"done": "✓", "running": "●", "blocked": "■", "ready": "○", "queued": "○", "dropped": "✕", "parked": "◐"}
METER_CELLS = {"running": "r", "blocked": "b", "ready": "y"}
METER_ORDER = {"d": 0, "r": 1, "b": 2, "y": 3}
# The page budget (150 KB for a whole run) is kept by what is left out, not by trimming text:
KEEP_DECISIONS = 5     # decisions shown open; the rest up to PAGE_DECISIONS fold behind "show more"
PAGE_DECISIONS = 25    # decisions on the page at all; older ones are counted and left to `board.py log`
TIMELINE_GAP = .0025   # the thinnest timeline bar (.25 %): spans closer than this merge into one
KEEP_NOTES = 4          # a running phase's latest notes; any other open phase shows its latest one

e = html.escape


def short(moment: datetime.datetime | None, now: datetime.datetime) -> str:
    """'14:30' today, '11-30 19:20' otherwise."""
    if moment is None:
        return ""
    return moment.strftime("%H:%M") if moment.date() == now.date() else moment.strftime("%m-%d %H:%M")


def approx(timed: bd.Timed | None) -> str:
    return "≈ " if timed is not None and timed.estimated else ""


def age(moment: datetime.datetime | None, now: datetime.datetime) -> str:
    return bd.duration((now - moment).total_seconds()) if moment else "—"


def pr_label(b: bd.Board, key: str | None) -> str:
    if not key:
        return ""
    repo, _, number = key.partition("#")
    own = b.repo or next(iter(b.repos), None)
    return f"#{number}" if repo == own else key


def link(text: str, href: str | None) -> str:
    return f'<a href="#{e(href)}">{e(text)}</a>' if href else f'<span class="ext">{e(text)}</span>'


def blocker_html(b: bd.Board, blockers: list[bd.Blocker]) -> str:
    phrase, href = bd.blocker_line(b, blockers)
    until = f" · until {e(blockers[0].until)}" if blockers[0].until and not blockers[0].target.endswith(blockers[0].until) else ""
    return link(phrase, href) + until


def park_text(owner: bd.Phase | bd.Task) -> str:
    """'parked until 08:00 — night rule' for a parked phase or task; '' when it is not parked."""
    park = bd.parked(owner.parks)
    if park is None:
        return ""
    return "parked" + (f" until {park.until}" if park.until else "") + (f" — {park.why}" if park.why else "")


def idle_spans(phase: bd.Phase) -> list[bd.Idle]:
    """Stalls and parked time alike: both are idle on the strip and the timeline."""
    return phase.idles + phase.parked_spans


def meter(b: bd.Board, phase: bd.Phase) -> str:
    done, total = bd.counts(b, phase)
    if total == 0:
        return '<span class="meter none" aria-hidden="true"></span>'
    if phase.state == "landed":
        return '<span class="meter full" aria-hidden="true"></span>'
    cells = []
    for ref in phase.tasks:
        task = b.tasks[ref]
        if task.extra or task.dropped or (not task.in_plan and any(b.tasks[r].in_plan for r in phase.tasks)):
            continue
        cells.append("d" if task.state == "done" else METER_CELLS.get(task.state, "q"))
    cells.sort(key=lambda c: METER_ORDER.get(c, len(METER_ORDER)))
    return f'<span class="meter" style="--n:{total}" aria-hidden="true">{"".join(f"<i class={c}></i>" for c in cells)}</span>'


def running_tasks(b: bd.Board, phase: bd.Phase) -> list[bd.Task]:
    return [b.tasks[r] for r in phase.tasks if b.tasks[r].state == "running"]


def task_label(task: bd.Task) -> str:
    return f"Task {task.id}" if not task.extra else (task.title or task.id)


def current_step(task: bd.Task) -> bd.Step | None:
    open_steps = [s for s in task.steps.values() if s.end is None]
    return open_steps[-1] if open_steps else None


def doing(b: bd.Board, phase: bd.Phase) -> str:
    """'Task 6 · fix round 1' for the running task(s) of a phase."""
    parts = []
    for task in running_tasks(b, phase)[:2]:
        step = current_step(task)
        what = step.title if step else ("review & fixes" if task.report else "implement")
        parts.append(f"{task_label(task)} · {what}")
    more = len(running_tasks(b, phase)) - 2
    return "; ".join(parts) + (f" +{more}" if more > 0 else "")


def sub_line(b: bd.Board, phase: bd.Phase, now: datetime.datetime) -> str:
    state = phase.state
    live = [bl for bl in phase.waits_on]
    if state == "running":
        text = e(doing(b, phase))
        if phase.eta:
            over = " over" if phase.eta < now else ""
            text += f' <span class="eta{over}">ETA {e(short(phase.eta, now))}</span>'
        if live:
            mine = [bl for bl in live if bl.holder == live[0].holder]
            text += f"{' · ' if text else ''}{e(live[0].holder)} waits on {blocker_html(b, mine)}"
        return f'<span class="sub r">{text}</span>'
    if state == "blocked":
        return f'<span class="sub b">blocked on {blocker_html(b, live)}</span>'
    if state == "ready":
        cleared = bd.recently_cleared(b, phase)
        text = "ready"
        if cleared:
            bl = cleared[0]
            what = f"{task_name(bl.holder)} unblocked" if "." in bl.holder else "unblocked"
            # What the fold calls the two ways a person ends a wait; anything else names a target.
            by = {"cleared": "", "answered": " by an answer"}.get(bl.cleared_by or "cleared", f" by {bl.cleared_by}")
            text += f' · <a href="#{e(bd.anchor(bl.target))}">{e(what + by)} · {e(short(bl.cleared, now))}</a>'
        return f'<span class="sub y">{text}</span>'
    if state == "waiting":
        targets = []
        for bl in live:
            phrase, href = bd.target_phrase(bl.target)
            kind, value = bd.parse_target(bl.target)
            targets.append(link(value if kind == "phase" else phrase, href))
        return f'<span class="sub">after {" · ".join(targets)}</span>'
    if state == "landed":
        when = short(phase.landed.at, now) if phase.landed else ""
        return f'<span class="sub">merged {approx(phase.landed)}{e(when)}</span>'
    if state == "dropped":
        return f'<span class="sub">dropped: {e(phase.dropped or "")}</span>'
    if state == "parked":
        text = next((t for t in map(park_text, [phase, *(b.tasks[r] for r in phase.tasks)]) if t), "parked")
        return f'<span class="sub">{e(text)}</span>'
    note = bd.newest_note(phase)
    return f'<span class="sub">{e(note.text) if note else "queued"}</span>'


def phase_time(phase: bd.Phase) -> str:
    if not phase.agent:
        return "—"
    mark = "≈ " if phase.estimated > 0.5 * phase.agent else ""
    title = f' title="{phase.estimated / phase.agent:.0%} estimated"' if phase.estimated else ""
    return f'<span{title}>{mark}{bd.short_hours(phase.active)}</span>'


def row(b: bd.Board, phase: bd.Phase, now: datetime.datetime) -> str:
    done, total = bd.counts(b, phase)
    count = f"{done}/{total}" if total else ("no plan" if phase.landed else "no plan yet")  # a roadmap-only row
    milestone = bd.milestone_text(b, phase)
    if milestone:
        count = f"{milestone} · {count}"
    top = ' <span class="badge top" title="the owner\'s top priority">top</span>' if phase.id in b.top else ""
    silent = phase.state == "running" and phase.last_at and (now - phase.last_at).total_seconds() > bd.silence_limit(b, now) * 60
    if phase.state == "landed":
        age_html = '<span class="ago age">✓</span>'
    elif phase.last_at:
        age_html = f'<span class="ago age{" warn" if silent else ""}" title="last event">{"⚠ " if silent else ""}{age(phase.last_at, now)} ago</span>'
    else:
        age_html = '<span class="ago age">—</span>'
    pr = pr_label(b, phase.pr)
    merged = b.prs.get(phase.pr or "")
    pr_html = f'{e(pr)}{" ✓" if merged and merged.state == "merged" else ""}' if pr else ""
    return (f'<details class="phase {phase.state}" id="{bd.anchor(phase.id)}"><summary>'
            f'<span class="nm"><span class="pid">{e(phase.id)}</span> {e(phase.name)} <span class="badge {phase.state}">{phase.state}</span>{top}</span>'
            f'<span class="mt">{meter(b, phase)}<span class="cnt">{count}</span></span>'
            f'<span class="tm" title="active time">{phase_time(phase)}</span>{age_html}'
            f'{sub_line(b, phase, now)}<span class="pr">{pr_html}</span></summary>{body(b, phase, now)}</details>')


def task_name(ref: str) -> str:
    """How a line names a task of its own phase: `T12` for P7.12, but `docs` for P7.docs."""
    task = ref.split(".", 1)[1]
    return f"T{task}" if task[:1].isdigit() else task


def chips(b: bd.Board, phase: bd.Phase) -> str:
    waits = []
    for bl in b.all_blockers:
        if b.phase_of(bl.holder) is not phase:
            continue
        holder = b.tasks.get(bl.holder)
        if bl.cleared is None and holder is not None and holder.state in ("done", "dropped"):
            continue  # a done task's blocker no longer says anything
        phrase, href = bd.target_phrase(bl.target)
        prefix = "" if bl.holder == phase.id else f"{task_name(bl.holder)} → "
        if bl.cleared or bl.waived:
            inner = f"{prefix}{phrase} ✓" if bl.cleared else f"{prefix}{phrase} · started ahead"
            chip = f'<span class="chip ok">{e(inner)}</span>'
        else:
            chip = f'<span class="chip blk">{e(prefix)}{link(phrase, href)}</span>'
        if chip not in waits:  # a task held twice on one target says it once
            waits.append(chip)
    unblocks = [f'<a class="chip" href="#{bd.anchor(p)}">{e(p)}</a>' for p in phase.unblocks]
    if not waits and not unblocks:
        return ""
    return ('<div class="graph">'
            + (f'<p><b>Waits on</b> {" ".join(waits)}</p>' if waits else "")
            + (f'<p><b>Unblocks</b> {" ".join(unblocks)}</p>' if unblocks else "") + "</div>")


def task_seconds(task: bd.Task) -> float:
    return sum((end - start).total_seconds() for start, end in task.intervals)


def task_right(b: bd.Board, task: bd.Task, now: datetime.datetime) -> str:
    if task.state == "done":
        if task.start is None or not task.intervals:
            return "no time"
        mark = "≈ " if (task.start.estimated or (task.end and task.end.estimated)) else ""
        fixes = f" · {task.fix_rounds} fix" if task.fix_rounds else ""
        return f"{mark}{bd.short_hours(task_seconds(task))}{fixes}"
    if task.state == "running":
        rounds = f" · round {task.fix_rounds}" if task.fix_rounds else ""
        return f"{bd.short_hours(task_seconds(task))}{rounds}"
    return task.state


def steps_html(task: bd.Task, now: datetime.datetime) -> str:
    if not task.steps:
        return ""
    items = []
    for step in task.steps.values():
        end = step.end or now
        span = f"{short(step.start, now)} → {'now' if step.end is None else short(step.end, now)} · {bd.duration((end - step.start).total_seconds())}"
        note = f" · {e(step.note)}" if step.note else ""
        items.append(f'<li{" class=now" if step.end is None else ""}><span class="sk {e(step.kind)}"></span>'
                     f'<span>{e(step.title)}</span><span class="st">{e(span)}{note}</span></li>')
    return f'<ol class="steps">{"".join(items)}</ol>'


def blocked_by(b: bd.Board, task: bd.Task) -> tuple:
    """What holds an unstarted blocked task: the key a run of such tasks shares (a need holds them all)."""
    own = b.live_on.get(task.ref, [])
    return tuple(bl.id for bl in own) if task.state == "blocked" and own and task.start is None else ()


def task_li(b: bd.Board, task: bd.Task, now: datetime.datetime, held: int = 1) -> str:
    """One open task. `held`: how many tasks from this one on share its blocker; 0 for a task whose
    blocker the row above already named (the note is said once per run, not once per task)."""
    extra = ' <span class="tag">extra · not in N/M</span>' if task.extra else ""
    detail = ""
    own = b.live_on.get(task.ref, [])
    if task.state == "blocked" and own and held:
        bl = own[0]
        also = f" · holds the next {held - 1} too" if held > 1 else ""
        detail = (f'<span class="tnote">on {blocker_html(b, own)} — {e(bl.what)} · since {e(short(bl.since, now))}'
                  f'{" (clock stopped)" if task.start else ""}{also}</span>')
    if task.state == "running":
        detail = steps_html(task, now)
    if task.state == "parked":
        detail = f'<span class="tnote">{e(park_text(task) or park_text(b.phases[task.phase]))}</span>'
    number = task.id if not task.extra else "+"
    return (f'<li id="{bd.anchor(task.ref)}" class="{task.state}"><span class="tn"><span class="mark">{MARKS.get(task.state, "○")}</span>{e(number)}</span>'
            f'<span class="tt">{e(task.title or task.id)}{extra}{detail}</span><span class="tr">{e(task_right(b, task, now))}</span></li>')


def light_li(b: bd.Board, task: bd.Task, now: datetime.datetime) -> str:
    """A done, dropped or not-started task: its number, title and, for a done one, its time. The state
    is the row's class, drawn as its mark; it is not written out a second time."""
    right = task_right(b, task, now) if task.state in ("done", "dropped") else ""
    tr = f'<span class="tr">{e(right)}</span>' if right else ""
    number = task.id if not task.extra else "+"
    return (f'<li id="{bd.anchor(task.ref)}" class="{task.state} lt"><span class="tn">{e(number)}</span>'
            f'<span class="tt">{e(task.title or task.id)}</span>{tr}</li>')


def tasks_html(b: bd.Board, phase: bd.Phase, now: datetime.datetime) -> str:
    """Every task of a phase, whatever its state: the open ones in full, the done and dropped ones folded
    under their count, so a long phase stays short until it is opened. The owner reads the page to see
    what a phase consists of, not only what it has left."""
    tasks = [b.tasks[r] for r in phase.tasks]
    if not tasks:
        return ""
    closed = [t for t in tasks if t.state in ("done", "dropped")]
    rest = [t for t in tasks if t.state not in ("done", "dropped")]
    head = ""
    if closed:
        done = sum(1 for t in closed if t.state == "done")
        dropped = f" · ✕ {len(closed) - done} dropped" if len(closed) > done else ""
        rows = "".join(light_li(b, t, now) for t in closed)
        head = (f'<li class="earlier"><details class="closed"><summary>✓ {done} done{dropped}</summary>'
                f'<ol class="tasks">{rows}</ol></details></li>')
    items, i = [], 0
    while i < len(rest):
        key = blocked_by(b, rest[i])
        run = 1
        while key and i + run < len(rest) and blocked_by(b, rest[i + run]) == key:
            run += 1
        plain = rest[i].state in ("queued", "ready") and not key
        items.append(light_li(b, rest[i], now) if plain else task_li(b, rest[i], now, run))
        items += [task_li(b, t, now, 0) for t in rest[i + 1:i + run]]
        i += run
    return f'<ol class="tasks">{head}{"".join(items)}</ol>'


def strip_html(b: bd.Board, phase: bd.Phase, now: datetime.datetime) -> str:
    tasks = [b.tasks[r] for r in phase.tasks if b.tasks[r].start is not None]
    if not tasks:
        return ""
    start = min(t.start.at for t in tasks)
    end = phase.landed.at if phase.landed else now
    span = max((end - start).total_seconds(), 60)

    def pct(moment: datetime.datetime) -> float:
        return max(0.0, min(100.0, (moment - start).total_seconds() / span * 100))

    segs = []
    for task in sorted(tasks, key=lambda t: t.start.at):
        est = " est" if task.start.estimated or (task.end and task.end.estimated) else ""
        cls = "seg run" if task.state == "running" else "seg"
        for s, t in task.intervals:
            segs.append(f'<span class="{cls}{est}" style="left:{pct(s):.2f}%;width:{max(pct(t) - pct(s), .35):.2f}%"></span>')
        task_end = task.end.at if task.end else now
        for s, t in bd.subtract((task.start.at, task_end), [(a, z) for a, z in task.intervals]):
            segs.append(f'<span class="seg blk" style="left:{pct(s):.2f}%;width:{max(pct(t) - pct(s), .35):.2f}%"></span>')
    for idle in idle_spans(phase):
        segs.append(f'<span class="seg idle" style="left:{pct(idle.since):.2f}%;width:{max(pct(idle.until) - pct(idle.since), .3):.2f}%"></span>')
    now_line = '<span class="nowline"></span>' if not phase.landed else ""
    return (f'<div class="strip" role="img" aria-label="{e(phase.id)} tasks over time">{"".join(segs)}{now_line}</div>'
            f'<p class="axis"><span>{e(start.strftime("%m-%d %H:%M"))}</span><span>{"now" if not phase.landed else e(end.strftime("%m-%d %H:%M"))}</span></p>')


def notes_html(b: bd.Board, phase: bd.Phase, now: datetime.datetime) -> str:
    keep = KEEP_NOTES if phase.state == "running" else 1
    notes = sorted(phase.notes, key=lambda n: n.at, reverse=True)[:keep]
    if not notes:
        return ""
    changes = [t.start.at for t in (b.tasks[r] for r in phase.tasks) if t.start] + \
              [t.end.at for t in (b.tasks[r] for r in phase.tasks) if t.end]
    newest_change = max(changes) if changes else None
    items = []
    for note in notes:
        old = newest_change is not None and note.at < newest_change
        tail = ' <span class="ago">(older than the last state change)</span>' if old else f' <span class="ago">{age(note.at, now)}</span>'
        mark = "≈ " if note.prov in bd.ESTIMATED else ""
        items.append(f'<li{" class=old" if old else ""}><time>{mark}{e(short(note.at, now))}</time> {e(note.text)}{tail}</li>')
    return f'<h4>Notes</h4><ul class="notes">{"".join(items)}</ul>'


def body(b: bd.Board, phase: bd.Phase, now: datetime.datetime) -> str:
    """A phase's detail. A landed or dropped phase is history: its totals and its folded task list, no strip."""
    idle = sum((i.until - i.since).total_seconds() for i in idle_spans(phase))
    fixes = sum(b.tasks[r].fix_rounds for r in phase.tasks)
    kv = [("Active", bd.short_hours(phase.active)), ("Agent-hours", bd.short_hours(phase.agent))]
    if idle:
        kv.append(("Idle", bd.short_hours(idle)))
    if fixes:
        kv.append(("Fix rounds", str(fixes)))
    closed = phase.landed is not None or phase.dropped is not None
    if closed:
        done, total = bd.counts(b, phase)
        kv.insert(0, ("Tasks", f"{done}/{total}"))
        if phase.landed:
            kv.append(("Landed", short(phase.landed.at, now)))
    kv_html = "".join(f"<div><dt>{e(k)}</dt><dd>{e(v)}</dd></div>" for k, v in kv)
    if phase.branch and not closed:
        kv_html += f"<div><dt>Branch</dt><dd><code>{e(phase.branch)}</code></dd></div>"
    if closed:
        return f'<div class="pbody"><dl class="kv">{kv_html}</dl>{tasks_html(b, phase, now)}</div>'
    goal = f'<p class="goal">{e(phase.goal)}</p>' if phase.goal else ""
    strip = strip_html(b, phase, now) if phase.state == "running" else ""  # the others are as compact as a waiting one
    return (f'<div class="pbody">{goal}{chips(b, phase)}<dl class="kv">{kv_html}</dl>'
            f'{tasks_html(b, phase, now)}{strip}{notes_html(b, phase, now)}</div>')


def stat(label: str, value: str, sub: str = "", cls: str = "", bar: float | None = None) -> str:
    meter_html = f'<div class="bigbar"><i style="width:{bar:.1f}%"></i></div>' if bar is not None else ""
    return (f'<div class="stat" role="listitem"><b>{label}</b><div class="v{cls}">{value}</div>{meter_html}'
            + (f'<div class="s">{sub}</div>' if sub else "") + "</div>")


def masthead(b: bd.Board, phases: list[bd.Phase], side: list[bd.Phase], now: datetime.datetime) -> str:
    landed = sum(1 for p in phases if p.landed)
    done = total = 0
    for p in phases + side:
        d, t = bd.counts(b, p)
        done, total = done + d, total + t
    states = {s: sum(1 for p in phases if p.state == s) for s in ("running", "blocked", "ready", "parked")}
    owner = [bl for bl in b.all_blockers if bl.cleared is None and bl.target.startswith("owner:")]
    side_landed = sum(1 for p in side if p.landed)
    agent_mark = "≈ " if b.agent and b.estimated / b.agent > 0.10 else ""
    pct = done / total * 100 if total else 0
    data_at = b.last_logged
    stats = [
        stat("Phases landed", f"{landed} <small>of {len(phases)}</small>",
             f"+ {side_landed} side lane{'s' if side_landed != 1 else ''} landed" if side else ""),
        stat("Tasks done", f'{done} <small>of {total}</small>', cls="", bar=pct),
        stat("Elapsed", e(bd.duration(b.elapsed)), f"since {e(b.first_at.strftime('%m-%d %H:%M'))}" if b.first_at else ""),
        stat("Agent-hours", f"{agent_mark}{e(bd.short_hours(b.agent))}", "summed over parallel lanes"),
        f'<div class="stat" role="listitem"><b>Now</b><div class="pills"><span class="pill r">{states["running"]} running</span>'
        f'<span class="pill b">{states["blocked"]} blocked</span><span class="pill y">{states["ready"]} ready</span>'
        + (f'<span class="pill">{states["parked"]} parked</span>' if states["parked"] else "") + '</div>'
        f'<div class="s">{len(owner)} waiting on you</div></div>',
        stat("Data as of", e(data_at.strftime("%m-%d %H:%M:%S")) if data_at else "—",
             f'<span data-rendered="{now.astimezone().isoformat()}">rendered {e(now.strftime("%H:%M:%S"))}</span>', " sm"),
    ]
    summary = f'<p class="lede">{e(b.summary)}</p>' if b.summary else ""
    return (f'<header><p class="eyebrow">{e(b.name or "board")} · status board</p><h1>{e(b.title or b.name)}</h1>'
            f'{summary}<div class="stats" role="list">{"".join(stats)}</div></header>')


def waiting_on_you(b: bd.Board, now: datetime.datetime) -> str:
    owner = [bl for bl in b.all_blockers if bl.cleared is None and bl.target.startswith("owner:")]
    if not owner:
        return ""
    items = "".join(f'<li><b>{e(bl.target[6:])}</b> {e(bl.what) if bl.what != bl.target[6:] else ""}'
                    f'<span class="h"> · {e(bl.id)} holds <a href="#{bd.anchor(bl.holder)}">{e(bl.holder)}</a> · since {e(short(bl.since, now))}</span></li>'
                    for bl in owner)
    return f'<section class="callout" aria-label="Waiting on you"><h2>Waiting on you</h2><ul>{items}</ul></section>'


def now_section(b: bd.Board, phases: list[bd.Phase], now: datetime.datetime) -> str:
    running = [p for p in phases if p.state == "running"]
    if not running:
        return ""
    items = []
    for phase in sorted(running, key=lambda p: p.last_at or now):
        note = bd.newest_note(phase)
        text = e(doing(b, phase))
        if note:
            text += f": {e(note.text)}"
        if phase.eta:
            text += f" · ETA {e(short(phase.eta, now))}"
        quiet = (now - phase.last_at).total_seconds() if phase.last_at else 0
        warn = quiet > bd.silence_limit(b, now) * 60
        items.append(f'<li><a class="pid" href="#{bd.anchor(phase.id)}">{e(phase.id)}</a><span>{text}</span>'
                     f'<span class="ago{" warn" if warn else ""}">{"⚠ no event " if warn else ""}{age(phase.last_at, now)}</span></li>')
    return f'<section class="now" aria-label="Now"><h2>Now</h2><ul>{"".join(items)}</ul></section>'


def phase_groups(b: bd.Board, phases: list[bd.Phase], side: list[bd.Phase], now: datetime.datetime) -> str:
    out = []
    for key, label, states in GROUPS:
        items = [p for p in phases if p.state in states]
        if items:
            out.append(f'<section class="group"><h3>{label} <span class="gc">{len(items)}</span></h3>'
                       f'<div class="rows">{"".join(row(b, p, now) for p in items)}</div></section>')
    landed = sorted((p for p in phases if p.state == "landed"), key=lambda p: p.landed.at, reverse=True)
    if landed:
        ids = " · ".join(p.id for p in landed)
        out.append(f'<details class="group landed-group" id="landed"><summary><h3>Landed <span class="gc">{len(landed)}</span></h3>'
                   f'<span class="gsum">{e(ids)}</span></summary><div class="rows">{"".join(row(b, p, now) for p in landed)}</div></details>')
    dropped = [p for p in phases if p.state == "dropped"]
    if dropped:
        out.append(f'<details class="group landed-group" id="dropped"><summary><h3>Dropped <span class="gc">{len(dropped)}</span></h3></summary>'
                   f'<div class="rows">{"".join(row(b, p, now) for p in dropped)}</div></details>')
    if side:
        items = []
        for p in side:
            done, total = bd.counts(b, p)
            mark = "✓" if p.landed else MARKS.get(p.state, "○")
            items.append(f'<li id="{bd.anchor(p.id)}"><span class="mark">{mark}</span><span class="pid">{e(p.id)}</span> {e(p.name)}'
                         f' <span class="cnt">{done}/{total}</span><span class="pr">{e(pr_label(b, p.pr))}</span></li>')
        out.append(f'<section class="group"><h3>Side lanes <span class="gc">{len(side)}</span></h3>'
                   f'<div class="side"><ul>{"".join(items)}</ul></div></section>')
    return f'<section aria-label="Phases" style="display:grid;gap:16px"><h2>Phases</h2>{"".join(out)}</section>'


def timeline(b: bd.Board, phases: list[bd.Phase], now: datetime.datetime) -> str:
    rows = []
    for phase in phases:
        spans = [iv for r in phase.tasks for iv in b.tasks[r].intervals]
        if spans:
            rows.append((min(s for s, _ in spans), phase, spans))
    if not rows or b.first_at is None:
        return ""
    start = min(min(r[0] for r in rows), b.first_at)
    span = max((now - start).total_seconds(), 60)

    def pct(moment: datetime.datetime) -> float:
        return max(0.0, min(100.0, (moment - start).total_seconds() / span * 100))

    out = []
    for _, phase, spans in sorted(rows, key=lambda r: r[0]):
        merged: list[list] = []
        for s, t in sorted(spans):  # a gap narrower than the thinnest bar draws as no gap: one segment
            if merged and (s - merged[-1][1]).total_seconds() <= span * TIMELINE_GAP:
                merged[-1][1] = max(merged[-1][1], t)
            else:
                merged.append([s, t])
        est = " est" if phase.agent and phase.estimated > 0.5 * phase.agent else ""
        segs = [f'<span class="seg {phase.state}{est}" style="left:{pct(s):.2f}%;width:{max(pct(t) - pct(s), .25):.2f}%"></span>'
                for s, t in merged]
        segs += [f'<span class="seg idle" style="left:{pct(i.since):.2f}%;width:{max(pct(i.until) - pct(i.since), .25):.2f}%"></span>'
                 for i in idle_spans(phase)]
        if phase.landed:
            segs.append(f'<span class="land" style="left:{pct(phase.landed.at):.2f}%" title="landed {e(short(phase.landed.at, now))}"></span>')
        out.append(f'<div class="tl-row"><a class="tl-name" href="#{bd.anchor(phase.id)}"><span class="pid">{e(phase.id)}</span> '
                   f'<span class="nmtxt">{e(phase.name)}</span></a><span class="tl-time">{e(bd.short_hours(phase.active))}</span>'
                   f'<div class="tl-track">{"".join(segs)}<span class="nowline"></span></div></div>')
    days = []
    day = datetime.datetime.combine(start.date() + datetime.timedelta(days=1), datetime.time())
    step = max(1, int(span // 86400 // 6) + 1)
    while day < now:
        days.append(f'<span class="tick" style="left:{pct(day):.2f}%">{e(day.strftime("%a %d"))}</span>')
        day += datetime.timedelta(days=step)
    out.append(f'<div class="tl-row axis-row"><span></span><span></span><div class="tl-track">{"".join(days)}</div></div>')
    legend = ('<ul class="legend"><li><span class="sw" style="background:var(--done)"></span>active, landed</li>'
              '<li><span class="sw" style="background:var(--running)"></span>active, running</li>'
              '<li><span class="sw" style="background:var(--blocked)"></span>active, now blocked</li>'
              '<li><span class="sw seg idle"></span>idle: a stall, or parked</li>'
              '<li><span class="sw seg est" style="background:var(--done)"></span>estimated (from git or ordering)</li>'
              '<li><span class="land" style="position:static;margin:0;display:inline-block"></span>landed</li>'
              '<li><span class="sw" style="background:var(--accent);width:2px"></span>now</li></ul>')
    return (f'<section aria-label="Timeline" style="display:grid;gap:6px"><h2>Timeline · {e(bd.duration(b.elapsed))} elapsed</h2>'
            f'<div class="tl">{"".join(out)}{legend}</div></section>')


def entries(items: list[str]) -> str:
    return f'<ul class="entries">{"".join(items)}</ul>'


def decisions(b: bd.Board, now: datetime.datetime) -> str:
    items = sorted(b.decisions, key=lambda d: d.at, reverse=True)
    if not items:
        return ""

    def li(d: bd.Decision) -> str:
        mark = "≈ " if d.prov in bd.ESTIMATED else ""
        phase = f' <a href="#{bd.anchor(d.phase)}">{e(d.phase)}</a>' if d.phase and d.phase in b.phases else ""
        return f'<li><time>{mark}{e(d.at.strftime("%m-%d %H:%M"))}</time><span><span class="by">{e(d.by)}</span>{e(d.text)}{phase}</span></li>'

    head = entries([li(d) for d in items[:KEEP_DECISIONS]])
    rest = items[KEEP_DECISIONS:PAGE_DECISIONS]
    older = len(items) - PAGE_DECISIONS
    left_out = (f'<p class="more-note">{older} earlier decision{"s are" if older != 1 else " is"} in the store: '
                f'<code>board.py log --type decide --tail {len(items)}</code></p>') if older > 0 else ""
    more = (f'<details class="more" id="decisions-more"><summary>{len(rest)} more · show</summary>'
            f'{entries([li(d) for d in rest])}{left_out}</details>') if rest else ""
    return (f'<details class="fold" id="decisions" open><summary><h2>Decisions</h2><span class="fs">{len(items)} · newest '
            f'{e(items[0].at.strftime("%m-%d %H:%M"))}</span></summary><div class="fold-body">{head}{more}</div></details>')


def followups(b: bd.Board, now: datetime.datetime) -> str:
    items = list(b.followups.values())
    if not items:
        return ""
    open_ = sorted((f for f in items if not f.closed), key=lambda f: f.at, reverse=True)
    closed = sorted((f for f in items if f.closed), key=lambda f: f.closed, reverse=True)

    def li(f: bd.FollowUp) -> str:
        phase = f' <a href="#{bd.anchor(f.phase)}">{e(f.phase)}</a>' if f.phase and f.phase in b.phases else ""
        note = f" — closed: {e(f.note)}" if f.closed and f.note else (f" — tracks {e(f.tracks)}" if f.tracks else "")
        return f'<li><time><span class="fid">{e(f.id)}</span> {e(f.at.strftime("%m-%d"))}</time><span>{e(f.text)}{phase}{note}</span></li>'

    more = (f'<details class="more" id="followups-closed"><summary>{len(closed)} closed</summary>{entries([li(f) for f in closed])}</details>'
            if closed else "")
    return (f'<details class="fold" id="followups"><summary><h2>Follow-ups</h2><span class="fs">{len(open_)} open · {len(closed)} closed</span></summary>'
            f'<div class="fold-body">{entries([li(f) for f in open_])}{more}</div></details>')


def gaps(b: bd.Board) -> str:
    items = [g for g in b.gaps.values() if not g.acked]
    if not items:
        return ""
    lis = [f'<li><time>{e(g.ref or "#" + g.id)}</time><span>{e(g.text)} <span class="fid">#{e(g.id)}</span></span></li>' for g in items]
    return (f'<details class="fold" id="gaps"><summary><h2>Import gaps</h2><span class="fs">{len(items)} could not be inferred · '
            f'dismiss with <code>board.py import --ack N</code></span></summary><div class="fold-body">{entries(lis)}</div></details>')


def footer(b: bd.Board, now: datetime.datetime) -> str:
    offset = now.astimezone().strftime("%z")
    zone = f"UTC{offset[:3]}:{offset[3:]}" if offset else "local time"
    return (f'<footer><p>Generated {e(now.strftime(bd.STAMP_FORMAT))} ({zone}) from {b.count:,} events · seq {b.seq} · '
            f'hash {e(b.hash)} · schema {bd.SCHEMA}.</p><dl>'
            '<dt>Elapsed</dt><dd>wall clock since the first event (until the last landing, once every phase has landed).</dd>'
            '<dt>Agent-hours</dt><dd>every task\'s running time summed across lanes, blocked time excluded; larger than elapsed because lanes run in parallel.</dd>'
            '<dt>Active</dt><dd>per phase: the union of its tasks\' running intervals.</dd>'
            '<dt>≈</dt><dd>estimated from git or ordering, not logged.</dd></dl></footer>')


def ordered_phases(b: bd.Board) -> list[bd.Phase]:
    """The phases in page order: the top phases first, then by --order, then as added."""
    ids = list(b.phases)
    return sorted(b.phases.values(), key=lambda p: (p.id not in b.top, p.order if p.order is not None else 10**6, ids.index(p.id)))


def render(b: bd.Board, now: datetime.datetime) -> str:
    """The whole page for a fold; derives it at `now` first."""
    bd.derive(b, now)
    ordered = ordered_phases(b)
    side = [p for p in ordered if p.group == "side"]
    phases = [p for p in ordered if p.group != "side"]
    title = f"{(b.name or 'Run').capitalize()} Status Board"
    body_html = "".join((
        masthead(b, [p for p in phases if not p.dropped], side, now),
        waiting_on_you(b, now),
        now_section(b, phases, now),
        phase_groups(b, phases, side, now),
        timeline(b, phases + side, now),
        f'<section aria-label="Record" style="display:grid;gap:8px">{decisions(b, now)}{followups(b, now)}{gaps(b)}</section>',
        footer(b, now),
    ))
    script = SCRIPT % (json.dumps(b.name or b.title).replace("</", "<\\/"), bd.silence_limit(b, now))
    return (f'<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            f'<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n'
            f'<meta name="board-hash" content="{e(b.hash)}">\n<meta name="board-seq" content="{b.seq}">\n'
            f'<meta name="board-schema" content="{bd.SCHEMA}">\n<title>{e(title)}</title>\n'
            f'<meta name="description" content="{e(b.summary or b.title)}">\n'
            f'<style>\n{THEME}{LAYOUT}</style>\n</head>\n<body>\n<div class="page">\n{body_html}\n</div>\n{script}\n</body>\n</html>\n')


# =================================================================================================
# The offline page: a Markdown status list (render --local, status --markdown)
# =================================================================================================

MARKDOWN_DECISIONS = 10

# One leading emoji per task, phase and follow-up instead of a checkbox, so "in progress" shows at a
# glance. Every derived state maps to one; "waiting" (a phase held before it started) reads as not started.
MARKDOWN_STATE = {"done": "✅", "landed": "✅", "running": "🔄", "blocked": "⛔", "ready": "🟢", "parked": "⏸️",
                  "queued": "⬜", "waiting": "⬜", "dropped": "🗑️"}
MARKDOWN_LEGEND = "✅ done · 🔄 running · ⛔ blocked · 🟢 ready · ⏸️ parked · ⬜ not started · 🗑️ dropped"
MARKDOWN_OWNER = "👉"


def _md_why(b: bd.Board, ref: str) -> str | None:
    why = [bl.what for bl in b.all_blockers if bl.cleared is None and bl.holder == ref]
    return why[0] if why else None


def _md_task(b: bd.Board, task: bd.Task) -> str:
    title = task.title or task.id
    icon = MARKDOWN_STATE.get(task.state, "⬜")
    if task.state == "dropped":
        return f"  - {icon} ~~{task.ref} {title}~~"
    line = f"  - {icon} {task.ref} {title}"
    why = _md_why(b, task.ref) if task.state == "blocked" else None
    return line + (f" — {why}" if why else "")


def _md_phase(b: bd.Board, phase: bd.Phase) -> list[str]:
    done, total = bd.counts(b, phase)
    state = "landed" if phase.landed else phase.state
    head = f"- {MARKDOWN_STATE.get(state, '⬜')} {phase.id} {phase.name}"
    if phase.landed:
        head += " — landed" + (f" ({phase.land_pr})" if phase.land_pr else "")
    else:
        detail = "waiting" if phase.state == "waiting" else ""
        if total:
            detail += (", " if detail else "") + f"{done}/{total}"
        milestone = bd.milestone_text(b, phase)
        if milestone:
            detail += f", {milestone}"
        if phase.id in b.top:
            detail = f"TOP, {detail}" if detail else "TOP"
        why = _md_why(b, phase.id) if phase.state in ("blocked", "waiting") else None
        if why:
            detail += (": " if detail else "") + why
        if detail:
            head += f" — {detail}"
    lines = [head]
    note = bd.newest_note(phase)
    if note and not phase.landed:
        lines.append(f"  - _{note.text}_")
    if not phase.landed:
        lines.extend(_md_task(b, b.tasks[ref]) for ref in phase.tasks)
    return lines


def render_markdown(b: bd.Board, now: datetime.datetime) -> str:
    """The board as a Markdown list, one state emoji per item (MARKDOWN_LEGEND). Derives it at `now` first."""
    bd.derive(b, now)
    ordered = ordered_phases(b)
    phases = [p for p in ordered if not p.dropped]
    landed = sum(1 for p in phases if p.landed)
    done = total = 0
    for p in phases:
        d, t = bd.counts(b, p)
        done, total = done + d, total + t
    out = [f"# {b.title or b.name}", "",
           f"{landed}/{len(phases)} phases landed · {done}/{total} tasks · updated {now:%Y-%m-%d %H:%M} (seq {b.seq})", "",
           MARKDOWN_LEGEND]
    if b.summary:
        out += ["", b.summary]
    owner = [bl for bl in b.all_blockers if bl.cleared is None and bl.target.startswith("owner:")]
    if owner:
        out += ["", "## Waiting on you", ""]
        out += [f"- {MARKDOWN_OWNER} {bl.id} {bl.target[len('owner:'):]} ({bl.holder})" for bl in owner]
    out += ["", "## Phases", ""]
    for p in phases:
        out += _md_phase(b, p)
    followups = list(b.followups.values())
    if followups:
        out += ["", "## Follow-ups", ""]
        out += [f"- {'✅' if f.closed else '⬜'} {f.id} {f.text}" + (f" ({f.phase})" if f.phase else "") for f in followups]
    if b.decisions:
        out += ["", "## Decisions", ""]
        out += [f"- {d.at:%Y-%m-%d %H:%M} {d.text} ({d.by})" for d in b.decisions[-MARKDOWN_DECISIONS:]]
    return "\n".join(out) + "\n"
