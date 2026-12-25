"""Campus Power Monitor – dashboard (look of the 6 Nov 2026 design), reading the analysis DuckDB.

  python dashboard/app.py --db ~/ITS_analysis_package/its.duckdb --analysis ~/ITS_analysis_package
  then open http://127.0.0.1:8050

Read-only: the dashboard never writes to the database and never talks to the meters or the lab PC.
New data appears after update.sh / update.bat has loaded the newest sciebo files.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
import threading
import time

import duckdb
import pandas as pd
import plotly.graph_objects as go
from dash import ALL, Dash, Input, Output, State, ctx, dcc, html, no_update

import auth
import eventlog
import floorplan
import alerts as al
import campus_calendar as cal
import daily
import devices
import forecast as fc
from data import HARMONIC_LIMITS, JANITZA, METERS, PENDING, TZ, DataSource, pick_week
from i18n import t

# Pages rebuilt only on navigation, not by the 60-s timer: they hold dropdowns (a rebuild resets them)
# or slow tables. A page still waiting for a slow result keeps refreshing until it is there.
NO_TICK = ("/nilm", "/meter", "/plan", "/pq", "/admin", "/forecast", "/files")
SLOW_KEY = {"/nilm": "nilm_daily", "/pq": "en50160", "/admin": ("health", 14)}
TXT = {
    "preparing": {"en": "This table is being calculated in the background (a few minutes after a restart). "
                        "The page fills in by itself.",
                  "de": "Diese Tabelle wird im Hintergrund berechnet (einige Minuten nach einem Neustart). "
                        "Die Seite füllt sich von selbst."},
    "password": {"en": "Password", "de": "Passwort"},
    "p_now_note": {"en": "sum of the five meters, mean of the newest 10 s",
                   "de": "Summe der fünf Zähler, Mittel der neuesten 10 s"},
    "wk_complete": {"en": "last complete week", "de": "letzte vollständige Woche"},
    "wk_running": {"en": "running week, preliminary: a verdict needs ≥ 90 % of the week, so it appears only "
                         "after the week has ended",
                   "de": "laufende Woche, vorläufig: ein Urteil braucht ≥ 90 % der Woche und erscheint daher erst "
                         "nach Wochenende"},
}

LIVE_REFRESH_MS = 10_000          # header pill and Overview live values; the Pi fetches the live file every 10 s


def tx(lang: str, key: str) -> str:
    return TXT[key].get(lang, TXT[key]["en"])

INK, INK2, INK3, LINE, ACCENT, LINK = "#10232B", "#3D4F57", "#5C6B70", "#E4E6E1", "#F0B429", "#A85A00"
PHASE_COLORS = {"l1": "#10232B", "l2": "#A85A00", "l3": "#4C7A8A", "n": "#8A968F", "total": "#10232B"}
# chart colours per theme (light / dark); the page colours themselves live in assets/style.css
PAL = {"light": dict(ink="#10232B", ink2="#33464E", ink3="#55666C", grid="#DDE2DA", axis="#8A968F", today="#D9480F", lastwk="#1F5F99",
                     l1="#10232B", l2="#A85A00", l3="#3F7F95", n="#8A968F", total="#10232B", band="rgba(16,35,43,0.10)",
                     heat0="#F4F5F0", bad="#9F1D20", ok="#1B5E33", hover="#FFFFFF", bandfill="rgba(31,95,153,0.14)"),
       "dark": dict(ink="#EAF0EC", ink2="#B9C7CB", ink3="#93A5AA", grid="#22363E", axis="#55707A", today="#F0B429", lastwk="#6CC4E0",
                    l1="#F0B429", l2="#FF8A4C", l3="#6CC4E0", n="#B9C7CB", total="#F0B429", band="rgba(240,180,41,0.15)",
                    heat0="#13232A", bad="#FF9B9E", ok="#7FD6A2", hover="#13232A", bandfill="rgba(108,196,224,0.16)")}
METER_COLORS = {"light": ["#10232B", "#A85A00", "#3F7F95", "#8A968F", "#E0A21A"], "dark": ["#F0B429", "#FF8A4C", "#6CC4E0", "#B9C7CB", "#7FD6A2"]}
_THEME = threading.local()                      # set at the start of each callback that draws charts


def set_theme(theme):
    _THEME.v = theme if theme in PAL else "light"


def pal() -> dict:
    return PAL[getattr(_THEME, "v", "light")]


def phase_color(p: str) -> str:
    return pal().get(p, pal()["ink"])


def phase_name(signal: str) -> str:
    p = phase_of(signal)
    return {"total": "Total"}.get(p, p.upper())


def power_factor(p, s_):
    """True power factor PF = P / S (includes harmonics; cos φ from the meter covers the 50 Hz part only)."""
    try:
        return abs(float(p)) / float(s_) if s_ is not None and p is not None and float(s_) > 0 else None
    except (TypeError, ValueError):
        return None


def meter_name(names: dict, m: str, lang: str) -> str:
    """The meters store German names (Einspeisung = incoming supply); show them in the page language."""
    n = names.get(m, "")
    if lang != "de":
        n = n.replace("Messung Einspeisung", t(lang, "feed_meas")).replace("Einspeisung", t(lang, "feed"))
    return n
FONT = "https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600;700&family=JetBrains+Mono:wght@400;600&display=swap"

SIGNAL_GROUPS = {
    "p": ("P per phase (W)", "P je Phase (W)", ["p_l1_w", "p_l2_w", "p_l3_w"]),
    "ptot": ("P total (W)", "P gesamt (W)", ["p_total_w"]),
    "q": ("Q per phase (var)", "Q je Phase (var)", ["q_l1_var", "q_l2_var", "q_l3_var"]),
    "u": ("Voltage L-N (V)", "Spannung L-N (V)", ["u_l1n_v", "u_l2n_v", "u_l3n_v"]),
    "i": ("Current (A)", "Strom (A)", ["i_l1_a", "i_l2_a", "i_l3_a", "i_n_a"]),
    "thdu": ("THD-U (%)", "THD-U (%)", ["thd_u_l1_pct", "thd_u_l2_pct", "thd_u_l3_pct"]),
    "thdi": ("THD-I (%)", "THD-I (%)", ["thd_i_l1_pct", "thd_i_l2_pct", "thd_i_l3_pct"]),
    "pf": ("cos φ, fundamental only (–)", "cos φ, nur Grundschwingung (–)", ["cosphi_l1", "cosphi_l2", "cosphi_l3"]),
    "f": ("Frequency (Hz)", "Frequenz (Hz)", ["f_hz"]),
}
RANGES = {"15m": (0.25, "1s"), "1h": (1, "1s"), "6h": (6, "1s"), "24h": (24, "1min"), "7d": (24 * 7, "1min"), "all": (24 * 120, "10min")}


def phase_of(signal: str) -> str:
    for p in ("l1", "l2", "l3"):
        if f"_{p}" in signal:
            return p
    return "n" if "_n_" in signal else "total"


def fig_base(height=260):
    c = pal()
    f = go.Figure()
    f.update_layout(height=height, margin=dict(l=64, r=16, t=8, b=56), paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="rgba(0,0,0,0)", font=dict(family="IBM Plex Sans, Arial", size=12, color=c["ink2"]),
                    legend=dict(orientation="h", y=1.02, x=0, yanchor="bottom", font=dict(size=12)),
                    hovermode="x unified", hoverlabel=dict(bgcolor=c["hover"], font=dict(color=c["ink"]), namelength=-1),
                    colorway=METER_COLORS[getattr(_THEME, "v", "light")])
    for upd in (f.update_xaxes, f.update_yaxes):
        upd(gridcolor=c["grid"], linecolor=c["axis"], showline=True, linewidth=1.5, zeroline=False,
            title_font=dict(size=13, color=c["ink"]))
    return f


def time_axis(f, lang: str, start=None, end=None):
    """Same date format on every time axis: 24 h clock, dd.mm.; the date range goes into the axis title."""
    title = t(lang, "ax_time")
    if start is not None and end is not None:
        s, e = pd.Timestamp(start), pd.Timestamp(end) - pd.Timedelta(seconds=1)
        title += f" · {s:%d.%m.%Y}" if s.date() == e.date() else f" · {s:%d.%m.}–{e:%d.%m.%Y}"
    f.update_xaxes(title_text=title, hoverformat="%d.%m.%Y %H:%M:%S", tickformatstops=[
        dict(dtickrange=[None, 1000], value="%H:%M:%S"),
        dict(dtickrange=[1000, 43200000], value="%H:%M"),
        dict(dtickrange=[43200000, None], value="%a %d.%m.")])


def graph(fig):
    return html.Div(className="chart", children=dcc.Graph(figure=fig, config={"displaylogo": False, "responsive": True},
                                                          style={"width": "100%"}))


def kpi(label, value, unit, note):
    return html.Div(className="kpi", children=[html.Span(label, className="lbl"),
                                               html.Span([value, html.Small(unit)], className="val"),
                                               html.Span(note, className="note")])


def power_kpi(lang, kw):
    return kpi(t(lang, "k_power"), fmt(kw, 1, lang=lang), "kW", tx(lang, "p_now_note"))


def live_chip(lang, ts):
    """'Live: X min behind the meters'; assets/live_age.js recounts it every 5 s with the viewer's own clock."""
    ts = pd.Timestamp(ts)
    if ts.tzinfo is None:
        ts = ts.tz_localize(TZ)
    age = (pd.Timestamp.now(tz=TZ) - ts).total_seconds()
    return html.Span(f"{t(lang, 'delay')}: {age / 60:.1f} min", className="chip ok live-age",
                     **{"data-ts": str(int(ts.timestamp() * 1000)), "data-label": t(lang, "delay"), "data-behind": ""})


def card(title, children, right=None, cls="card", why=None):
    head = [html.H2(title)] + ([html.Span(right, className="small")] if right else [])
    extra = [html.P(why, className="why")] if why else []
    return html.Section(className=cls, children=[html.Div(head, className="card-head")] + extra + list(children))


WD = {"en": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], "de": ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]}


def wd(d, lang: str) -> str:
    """Short weekday name in the page language (strftime %a is always English here)."""
    return WD["de" if lang == "de" else "en"][pd.Timestamp(d).weekday()]


def fmt(v, nd=0, dash="–", lang="en"):
    if v is None or pd.isna(v):
        return dash
    s = f"{v:,.{nd}f}".replace(",", " ")
    return s.replace(".", ",") if lang == "de" else s


def table(df: pd.DataFrame, num_cols=(), verdict_cols=()):
    head = html.Tr([html.Th(c) for c in df.columns])
    rows = []
    for _, r in df.iterrows():
        cells = []
        for c in df.columns:
            v = r[c]
            if c in verdict_cols:
                cells.append(html.Td(html.Span(v, className=f"verdict v-{v}")))
            elif c in num_cols:
                cells.append(html.Td(v if isinstance(v, str) else fmt(v, 2), className="num"))
            else:
                cells.append(html.Td("" if pd.isna(v) else str(v)))
        rows.append(html.Tr(cells))
    return html.Div(className="scroll", children=html.Table(className="t", children=[html.Thead(head), html.Tbody(rows)]))


# =============================================================================================
def build_app(ds: DataSource, users: "auth.Users | None" = None, files_dir: str | None = None,
              secure_cookie: bool = False) -> Dash:
    app = Dash(__name__, title="Campus Power Monitor", external_stylesheets=[FONT], suppress_callback_exceptions=True,
               meta_tags=[{"name": "viewport", "content": "width=device-width, initial-scale=1"}])
    pages = [("/", "nav_overview"), ("/status", "nav_status"), ("/meter", "nav_meter"), ("/plan", "nav_plan"),
             ("/pq", "nav_pq"), ("/nilm", "nav_nilm"), ("/forecast", "nav_forecast"), ("/files", "nav_files"), ("/admin", "nav_admin")]
    server = app.server
    server.config["ITS_AUTH"] = users is not None
    if users is not None:
        auth.install(server, users, secure_cookie)
    install_files(server, ds, files_dir)

    _assets = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
    _first = lambda *ns: next((n for n in ns if os.path.isfile(os.path.join(_assets, n))), None)
    logo = _first("th-koeln-logo.svg", "th-koeln-logo.png")                     # official file, transparent background
    logo_dark = _first("th-koeln-logo-white.svg", "th-koeln-logo-white.png") or logo   # white version for dark mode
    app.layout = html.Div([
        dcc.Location(id="url"),
        dcc.Store(id="lang", storage_type="local", data="en"),
        dcc.Store(id="theme", storage_type="local", data="light"),
        dcc.Store(id="theme-applied"),
        dcc.Store(id="ack-open"),                       # meter whose acknowledge form is open (pauses the page refresh)
        dcc.Store(id="ack-ver", data=0),
        dcc.Interval(id="tick", interval=60_000),
        dcc.Interval(id="fast", interval=LIVE_REFRESH_MS),
        html.Header(className="top", children=[
            html.Div(className="top-in", children=[
                html.Div(id="data-until", className="top-left"),
                html.Div(className="brand", children=[
                    html.Div(className="brand-row", children=[html.Img(src=app.get_asset_url("bolt.svg"), width=30, height=30, alt=""),
                                                              html.B(id="brand")]),
                    html.Small(id="campus")]),
                html.Div(className="top-side", children=[
                  html.Img(src=app.get_asset_url(logo_dark), alt="TH Köln", className="top-logo") if logo_dark else html.Span(),
                  html.Div(className="top-right", children=[
                    html.Span(id="who", className="who"),
                    html.Div(className="btn-group", children=[
                        html.Button("EN", id="btn-en", className="lang-btn", n_clicks=0),
                        html.Button("DE", id="btn-de", className="lang-btn", n_clicks=0)]),
                    html.Div(className="btn-group", children=[      # light / dark: sun and moon, below the language
                        html.Button(html.Span(className="ico ico-sun"), id="btn-light", className="lang-btn", n_clicks=0),
                        html.Button(html.Span(className="ico ico-moon"), id="btn-dark", className="lang-btn", n_clicks=0)])])]),
            ]),
            html.Nav(id="nav", className="nav"),
        ]),
        html.Main(id="page", className="main"),
        html.Footer(className="foot", children=[
            html.Div(id="foot-txt", className="foot-txt")]),
    ])

    @app.callback(Output("theme", "data"), Input("btn-light", "n_clicks"), Input("btn-dark", "n_clicks"),
                  State("theme", "data"), prevent_initial_call=True)
    def set_theme_btn(_a, _b, cur):
        return {"btn-light": "light", "btn-dark": "dark"}.get(ctx.triggered_id, cur)

    app.clientside_callback(            # page colours switch in the browser at once (CSS variables)
        "function(th){document.documentElement.setAttribute('data-theme', th === 'dark' ? 'dark' : 'light'); return th;}",
        Output("theme-applied", "data"), Input("theme", "data"))

    @app.callback(Output("lang", "data"), Input("btn-en", "n_clicks"), Input("btn-de", "n_clicks"),
                  State("lang", "data"), prevent_initial_call=True)
    def set_lang(_a, _b, cur):
        return {"btn-en": "en", "btn-de": "de"}.get(ctx.triggered_id, cur)

    @app.callback(Output("nav", "children"), Output("brand", "children"), Output("campus", "children"),
                  Output("btn-en", "className"), Output("btn-de", "className"), Output("who", "children"),
                  Output("btn-light", "className"), Output("btn-dark", "className"),
                  Output("btn-light", "title"), Output("btn-dark", "title"), Output("foot-txt", "children"),
                  Input("url", "pathname"), Input("lang", "data"), Input("tick", "n_intervals"), Input("theme", "data"))
    def header(path, lang, _n, theme):
        me = auth.current()
        nav = [dcc.Link(t(lang, k), href=p, className="active" if (path or "/") == p else "")
               for p, k in pages if auth.allowed(me["role"], p)]
        who = [] if me["user"] == "local" else [html.Span(f"{me['name']} · {me['role']}"), " ",
                                                 html.A(tx(lang, "password"), href="/password"), " ",
                                                 html.A(t(lang, "logout"), href="/logout")]
        on = lambda x: "lang-btn on" if lang == x else "lang-btn"
        th = "dark" if theme == "dark" else "light"
        return nav, t(lang, "brand"), t(lang, "campus"), on("en"), on("de"), who, \
            "lang-btn on" if th == "light" else "lang-btn", "lang-btn on" if th == "dark" else "lang-btn", \
            t(lang, "theme_light"), t(lang, "theme_dark"), \
            [html.Div(t(lang, "foot_credit")), html.Div(t(lang, "foot_data"), className="small")]

    @app.callback(Output("data-until", "children"), Input("lang", "data"), Input("fast", "n_intervals"))
    def data_until(lang, _n):                         # every 10 s: only the live file's time (cheap), DuckDB if no live file
        try:
            live = ds.live_last()
            if live:
                ts = pd.Timestamp(live)
                ts = ts.tz_localize(TZ) if ts.tzinfo is None else ts
                age = (pd.Timestamp.now(tz=TZ) - ts).total_seconds() / 60
                return [html.Span([html.Span(className="dot"), f"{t(lang, 'latest')} ", html.B(f"{ts:%H:%M:%S}")], className="hchip"),
                        html.Span(f"{t(lang, 'delay')}: {age:.1f} min", className="hchip live-age",
                                  **{"data-ts": str(int(ts.timestamp() * 1000)), "data-label": t(lang, "delay"), "data-behind": ""})]
            last = ds.last_time()
            return html.Span(f"{t(lang, 'data_until')} {last:%d.%m.%Y %H:%M}" if last else t(lang, "no_data"), className="hchip")
        except duckdb.IOException:
            return no_update

    @app.callback(Output("ov-pnow", "children"), Input("ov-fast", "n_intervals"), State("lang", "data"), prevent_initial_call=True)
    def overview_live(_n, lang):                      # Overview only: newest total power from the live file (delay: header chip)
        lp = ds.live_power_kw()
        return no_update if lp is None else power_kpi(lang, lp["kw"])

    @app.callback(Output("md-meter", "value"), Output("md-signal", "value"), Output("md-range", "value"),
                  Input("md-meter", "id"), State("url", "search"))
    def meter_from_link(_id, search):
        """/meter?m=R3236&sig=i (link from an alert): preselect meter, signal group and 6 h."""
        q = dict(x.split("=", 1) for x in (search or "").lstrip("?").split("&") if "=" in x)
        if q.get("m") not in METERS:
            return METERS[0], "p", "1h"                  # real values: with no_update Dash never draws the page body
        return q["m"], q.get("sig") if q.get("sig") in SIGNAL_GROUPS else "p", "6h"

    @app.callback(Output("md-chart", "figure"), Output("md-state", "children"), Output("md-view", "data"), Output("md-ver", "data"),
                  Input("md-fast", "n_intervals"), Input("ts-back", "n_clicks"), Input("ts-fwd", "n_clicks"), Input("ts-live", "n_clicks"),
                  Input("md-chart", "relayoutData"), State("md-view", "data"), State("md-ver", "data"), State("md-meter", "value"), State("md-range", "value"),
                  State("md-signal", "value"), State("lang", "data"), State("theme", "data"), prevent_initial_call=True)
    def live_chart(_n, _b, _f, _l, moved, view, ver, meter, rng, group, lang, theme):
        """Meter detail chart: a new live file moves it on; Back/Forward or a drag stop it at another time, Live starts it again."""
        set_theme(theme)
        who, now_ver, hours = ctx.triggered_id, ds.live.version(), RANGES[rng][0]
        keep = (no_update,) * 4
        if who == "md-fast" and (view["end"] or view.get("hold") or now_ver == ver or hours > 24):
            return keep
        if who == "md-chart":
            what = drag_result(moved, hours, ds.last_time())
            if what is None:
                return keep
            if what == "hold":                        # zoomed in: leave the picture alone until Live is pressed
                return no_update, t(lang, "ts_zoomed"), {**view, "hold": True}, no_update
            view = {"end": None if what == "live" else what, "rev": view["rev"] + 1}
        elif who != "md-fast":
            view = {"end": next_view_end(view["end"], who, hours, ds.last_time()), "rev": view["rev"] + 1}
        try:
            f, _note, state = ts_figure(ds, lang, meter, rng, group, view["end"], view["rev"])
        except duckdb.IOException:                    # database update running: try again with the next tick
            return keep
        return f, state, view, now_ver

    ACK_IDS = ("ack-btn", "ack-sh4", "ack-shtom", "ack-save", "ack-cancel", "ack-undo")

    @app.callback(Output("ack-open", "data"), Output("ack-ver", "data"),
                  [Input({"type": k, "meter": ALL}, "n_clicks") for k in ACK_IDS],
                  State({"type": "ack-reason", "meter": ALL}, "value"), State({"type": "ack-note", "meter": ALL}, "value"),
                  State("ack-ver", "data"), prevent_initial_call=True)
    def ack_action(*args):
        """Acknowledge / shelve / undo. Only admin and staff (electricians); everything goes to state/acks.csv."""
        ver = args[-1] or 0
        trig = ctx.triggered_id
        if not isinstance(trig, dict) or not ctx.triggered or not ctx.triggered[0]["value"]:
            return no_update, no_update                  # a button was only (re)drawn, not clicked
        me = auth.current()
        if me["role"] not in auth.ACK_ROLES:
            return None, ver + 1
        m, kind = trig["meter"], trig["type"]
        if kind == "ack-btn":
            ACK_TYPING[me["user"]] = time.time()
            return m, ver + 1
        ACK_TYPING.pop(me["user"], None)
        if kind == "ack-cancel":
            return None, ver + 1
        st = ds.alert_state(wait=1.0)
        info = st["status"].get(m) if st and st is not PENDING else None
        level = info["level"] if info else ""
        sigs = ";".join(sorted(set(info["devs"]["signal"]))) if info is not None and len(info["devs"]) else ""
        log = dict(meter=m, level=level, user=me["user"], role=me["role"], signals=sigs)
        now = dt.datetime.now()
        if kind == "ack-save":
            vals = {s_["id"]["meter"]: s_.get("value") for s_ in ctx.states_list[0]}
            notes = {s_["id"]["meter"]: s_.get("value") for s_ in ctx.states_list[1]}
            reason = vals.get(m)
            if not reason:
                ACK_TYPING[me["user"]] = time.time()
                return m, ver + 1                        # reason is required; keep the form open
            eventlog.append("acks", action="ack", reason=reason, note=(notes.get(m) or "").strip()[:300], **log)
        elif kind in ("ack-sh4", "ack-shtom"):
            until = now + dt.timedelta(hours=4) if kind == "ack-sh4" else \
                dt.datetime.combine(now.date() + dt.timedelta(days=1), dt.time(8))
            eventlog.append("acks", action="shelve", reason="shelved", until=f"{until:%Y-%m-%d %H:%M:%S}", **log)
        elif kind == "ack-undo":
            eventlog.append("acks", action="undo", reason="undo", **log)
        return None, ver + 1

    @app.callback(Output("alert-panel", "children"), Input("ack-ver", "data"), State("ack-open", "data"),
                  State("lang", "data"), State("url", "pathname"), prevent_initial_call=True)
    def ack_refresh(_v, open_m, lang, path):
        return alert_panel(ds, lang or "en", open_m, live=(path or "").startswith("/status"))

    last_pages = {}                                   # (path, lang) -> last good page, shown while the DB is busy

    @app.callback(Output("page", "children"), Input("url", "pathname"), Input("lang", "data"), Input("tick", "n_intervals"),
                  Input("theme", "data"))
    def route(path, lang, _n, theme):
        set_theme(theme)
        me = auth.current()
        path = path or "/"
        if ctx.triggered_id == "tick" and time.time() - ACK_TYPING.get(me["user"], 0) < 600:
            return no_update                            # this user is typing an acknowledgement: do not wipe the form
        if ctx.triggered_id == "tick" and path in NO_TICK:
            key = SLOW_KEY.get(path)            # slow page: refresh while computing and once right after
            if key is None or not (ds.pending(key) or ds.heavy_age(key) < 150):
                return no_update
        if not auth.allowed(me["role"], path):
            first = auth.ROLES.get(me["role"], auth.ROLES["guest"])["pages"][0]
            return html.Div([t(lang, "not_allowed"), " ", dcc.Link(t(lang, "go_start"), href=first)], className="empty")
        try:
            if path == "/files":
                return page_files(ds, lang, files_dir, me)
            if path == "/plan":
                return page_plan(ds, lang)
            if ds.last_time() is None:
                return html.Div(t(lang, "no_data"), className="empty")
            page = {"/meter": page_meter, "/pq": page_pq, "/nilm": page_nilm, "/forecast": page_forecast,
                    "/admin": page_admin, "/status": page_status}.get(path, page_overview)(ds, lang)
            last_pages[(path, lang, theme)] = page
            return page
        except duckdb.IOException:
            return last_pages.get((path, lang, theme)) or html.Div(t(lang, "db_busy"), className="empty")

    @app.callback(Output("md-body", "children"), Input("md-meter", "value"), Input("md-range", "value"),
                  Input("md-signal", "value"), State("lang", "data"), State("theme", "data"))
    def meter_body(meter, rng, group, lang, theme):
        set_theme(theme)
        return meter_detail_body(ds, lang, meter or METERS[0], rng or "1h", group or "p")

    @app.callback(Output("nilm-body", "children"), Input("nilm-day", "date"), State("lang", "data"), State("theme", "data"),
                  prevent_initial_call=True)
    def nilm_day(day, lang, theme):
        set_theme(theme)
        return nilm_day_body(day, lang or "en")

    @app.callback(Output("ov-chart", "figure"), Input("ov-phase", "value"), State("lang", "data"), State("theme", "data"))
    def ov_chart(which, lang, theme):
        set_theme(theme)
        try:
            return overview_power_fig(ds, lang or "en", which or "total")
        except duckdb.IOException:
            return no_update

    @app.callback(Output("files-days", "children"), Input("files-fmt", "value"), State("lang", "data"), prevent_initial_call=True)
    def files_days(fmt_, lang):
        try:
            return files_days_table(ds, lang, files_dir, auth.current()["role"], fmt_ or "de")
        except duckdb.IOException:
            return no_update

    @app.callback(Output("ex-link", "href"), Input("ex-from", "date"), Input("ex-to", "date"), Input("ex-meters", "value"),
                  Input("ex-res", "value"), Input("files-fmt", "value"))
    def export_link(d0, d1, meters, res, fmt_):
        if not d0 or not d1:
            return "#"
        ms = list(METERS) if meters in (None, "all") else [meters]
        if res == "1s" and len(ms) != 1:
            ms = [METERS[0]]
        return export_href(str(d0)[:10], str(d1)[:10], ms, res or "1min", fmt_ or "de")

    @app.callback(Output("plan-fig", "figure"), Input("plan-floor", "value"), Input("tick", "n_intervals"),
                  State("lang", "data"))
    def plan_floor(key, _n, lang):                    # live kW every minute, floor choice kept
        return plan_fig(ds, key)

    return app


# =============================================================================================
def plan_now(ds: DataSource) -> tuple[dict, set]:
    """Power now (kW, 1-min mean) and the set of meters with data in the last 5 minutes."""
    lm = ds.latest_minute()
    seen = ds.last_seen()
    now = pd.Timestamp.now(tz=TZ)
    online = {m for m in METERS if m in seen.index and (now - seen.loc[m, "t"]).total_seconds() < 300}
    kw = {m: lm.loc[m].get("p_total_w", float("nan")) / 1000 for m in METERS if m in lm.index}
    return kw, online


def plan_fig(ds: DataSource, key: str | None) -> go.Figure:
    fl = floorplan.load_floors()
    loc = floorplan.load_locations(floors=fl)
    key = key if key in fl["floors"] else next(iter(fl["floors"]))
    kw, online = plan_now(ds)
    return floorplan.plan_figure(loc, fl, key, kw, online)


def page_plan(ds: DataSource, lang: str):
    fl = floorplan.load_floors()
    loc = floorplan.load_locations(floors=fl)
    first = next(iter(fl["floors"]))
    kw, online = plan_now(ds)
    rows = []
    for m in loc["meters"]:
        if not m.get("released", True):
            state = t(lang, "plan_not_released")
        elif m["id"] in online:
            state = f"{kw.get(m['id'], float('nan')):.1f} kW"
        else:
            state = t(lang, "st_offline")
        rows.append({"Meter": m["id"], t(lang, "plan_room"): m["room"], t(lang, "plan_floor"): m["floor"],
                     t(lang, "plan_now"): state,
                     t(lang, "plan_supplies"): ", ".join(m.get("supplies") or []) or t(lang, "plan_unconfirmed")})
    return [html.Div(className="row", children=[html.Div([html.Nav("Campus › " + t(lang, "nav_plan"), className="crumb"),
                                                          html.H1(t(lang, "plan_title"))])]),
            html.P(t(lang, "plan_intro"), className="small"),
            card(t(lang, "plan_view"), [
                html.Label([t(lang, "plan_floor"), dcc.Dropdown([{"label": p["title"], "value": k} for k, p in fl["floors"].items()],
                                                                first, id="plan-floor", clearable=False, style={"minWidth": "320px"})]),
                dcc.Graph(id="plan-fig", figure=plan_fig(ds, first),
                          config={"displaylogo": False, "responsive": True, "scrollZoom": True})]),
            card(t(lang, "plan_list"), [table(pd.DataFrame(rows))]),
            html.P(t(lang, "plan_note"), className="small")]


# =============================================================================================
PHASE_SIG = {"total": "p_total_w", "l1": "p_l1_w", "l2": "p_l2_w", "l3": "p_l3_w"}
SIG_LABEL = {"p_l1_w": "P L1", "p_l2_w": "P L2", "p_l3_w": "P L3", "i_l1_a": "I L1", "i_l2_a": "I L2", "i_l3_a": "I L3",
             "i_n_a": "I N", "thd_i_l1_pct": "THD-I L1", "thd_i_l2_pct": "THD-I L2", "thd_i_l3_pct": "THD-I L3"}
LEVEL_CHIP = {"alarm": "chip bad", "warning": "chip warn", "notice": "chip warn", "learning": "chip", "normal": "chip ok"}


def add_band(f, band: pd.DataFrame, signal: str, scale: float, lang: str):
    """Shaded normal band (10-min steps) behind a day chart; x in hours since midnight."""
    b = band[(band["signal"] == signal) & (band["n_days"] >= al.MIN_DAYS)].sort_values("slot") if len(band) else band
    if b is None or not len(b):
        return False
    x = list(b["slot"] * al.SLOT_MIN / 60) + [24]
    hi = list(b["hi"] / scale) + [b["hi"].iloc[-1] / scale]
    lo = list(b["lo"] / scale) + [b["lo"].iloc[-1] / scale]
    f.add_scatter(x=x, y=hi, mode="lines", line=dict(width=0, shape="hv"), showlegend=False, hoverinfo="skip")
    f.add_scatter(x=x, y=lo, mode="lines", line=dict(width=0, shape="hv"), fill="tonexty", fillcolor=pal()["bandfill"],
                  name=t(lang, "band_name").format(n=int(b["n_days"].min())), hoverinfo="skip")
    return True


def overview_power_fig(ds: DataSource, lang: str, which: str = "total"):
    c = pal()
    sig = PHASE_SIG.get(which, "p_total_w")
    last = ds.last_time()
    day = last.date()
    today = ds.campus_power_day(day, sig)
    cmp_day, cmp_lbl = day - dt.timedelta(days=7), t(lang, "last_week")
    cmp = ds.campus_power_day(cmp_day, sig)
    if cmp.empty:
        cmp_day, cmp_lbl = day - dt.timedelta(days=1), t(lang, "yesterday")
        cmp = ds.campus_power_day(cmp_day, sig)
    f = fig_base(400)
    f.add_vrect(x0=8, x1=18, fillcolor=ACCENT, opacity=0.10, line_width=0,
                annotation_text=t(lang, "lecture"), annotation_position="bottom left",
                annotation_font=dict(size=11, color=c["ink3"]))
    st = ds.alert_state(wait=3.0)
    if st is not PENDING and st:
        add_band(f, st["campus_band"], sig, 1000.0, lang)
    if len(cmp):
        x = cmp.index.hour + cmp.index.minute / 60
        f.add_scatter(x=x, y=cmp.values, name=f"{cmp_lbl} ({wd(cmp_day, lang)} {cmp_day:%d.%m.%Y})", line=dict(color=c["lastwk"], width=2),
                      hovertemplate="%{y:.1f} kW<extra></extra>")
    if len(today):
        x = today.index.hour + today.index.minute / 60
        f.add_scatter(x=x, y=today.values, name=f"{t(lang, 'today')} ({wd(day, lang)} {day:%d.%m.%Y})", line=dict(color=c["today"], width=3),
                      hovertemplate="%{y:.1f} kW<extra></extra>")
    f.update_xaxes(range=[0, 24], tickvals=[0, 3, 6, 9, 12, 15, 18, 21, 24], title_text=t(lang, "ax_time_day"),
                   ticktext=[f"{h:02d}:00" for h in (0, 3, 6, 9, 12, 15, 18, 21, 24)])
    f.update_yaxes(title_text=t(lang, "ax_kw") if which == "total" else f"{t(lang, 'ax_kw')} · {which.upper()}", rangemode="tozero")
    return f


def overview_compare(ds: DataSource, lang: str, last: dt.datetime):
    """Today so far vs the same time on the same weekday last week, for total and each phase (numbers behind the chart)."""
    def f():
        day = last.date()
        cut = last.hour * 60 + last.minute
        rows = []
        for key, sig in PHASE_SIG.items():
            today = ds.campus_power_day(day, sig)
            prev = ds.campus_power_day(day - dt.timedelta(days=7), sig)
            prev = prev[(prev.index.hour * 60 + prev.index.minute) <= cut] if len(prev) else prev
            e_t, e_p = today.sum() / 60 if len(today) else None, prev.sum() / 60 if len(prev) else None
            rows.append((key, e_t, e_p, today.max() if len(today) else None,
                         today.idxmax() if len(today) else None))
        return rows
    rows = ds.cached(("ov-compare", last.strftime("%Y%m%d%H"), last.minute // 5), f, ttl=300)
    F = lambda v, nd=0: fmt(v, nd, lang=lang)
    body = []
    for key, e_t, e_p, peak, peak_t in rows:
        diff = (e_t - e_p) / e_p * 100 if e_t is not None and e_p else None
        diff = 0.0 if diff is not None and round(diff) == 0 else diff
        cls = "bad-txt" if diff is not None and diff > 15 else ("ok-txt" if diff is not None and diff < -15 else None)
        body.append(html.Tr([html.Td(t(lang, "ph_total") if key == "total" else key.upper()),
                             html.Td(F(e_t, 1)), html.Td(F(e_p, 1)),
                             html.Td(html.B(("+" if diff and diff > 0 else "") + F(diff, 0) + " %" if diff is not None else "–"), className=cls),
                             html.Td(f"{F(peak, 1)} kW · {peak_t:%H:%M}" if peak_t is not None else "–")]))
    head = html.Tr([html.Th(""), html.Th(t(lang, "cmp_today").format(f"{last:%H:%M}")), html.Th(t(lang, "cmp_lastwk")),
                    html.Th(t(lang, "cmp_diff")), html.Th(t(lang, "cmp_peak"))])
    return card(t(lang, "cmp_title"), [html.Div(className="scroll", children=html.Table(
        className="t", children=[html.Thead(head), html.Tbody(body)])), html.P(t(lang, "cmp_why"), className="small")])


def fmt_sig(signal: str, v: float, lang: str) -> str:
    unit = al.BAND_SIGNALS.get(signal, "")
    if unit == "W":
        return f"{fmt(v / 1000, 2, lang=lang)} kW"
    return f"{fmt(v, 1, lang=lang)} {unit}"


def status_lines(info: dict, lang: str, devs: bool = True) -> list:
    """Readable lines for one meter's status: hard limits, deviating signals (devs), likely cause."""
    out = []
    for h in info["hard"]:
        k, *arg = h.split(":")
        out.append(t(lang, k).format(*arg))
    for r in info["devs"].itertuples() if devs else []:
        out.append(t(lang, "dev_line").format(sig=SIG_LABEL.get(r.signal, r.signal),
                                              dir=t(lang, "dev_up" if r.direction == "up" else "dev_down"),
                                              since=f"{pd.Timestamp(r.since):%H:%M}", val=fmt_sig(r.signal, r.value, lang),
                                              exp=fmt_sig(r.signal, r.expected, lang)))
    for cause in info["causes"]:
        k, *arg = cause.split(":")
        out.append("→ " + t(lang, k).format(*arg))
    return out


ACK_TYPING: dict[str, float] = {}      # user -> time the acknowledge form was opened (pauses that user's page refresh)
ACK_REASONS = ["checked_ok", "known_test", "known_use", "maintenance", "fault_fixed", "fault_open", "meas_problem", "false_alarm"]
ACTIVE = ("notice", "warning", "alarm")
SIG_GROUP_OF = lambda sig: "thdi" if sig.startswith("thd_i") else ("i" if sig.startswith("i_") else ("p" if sig.startswith("p_") else "u"))


def episode_start(m: str):
    """When the meter last left normal (from the alarm log); None if unknown."""
    a = eventlog.read("alarms", 7)
    a = a[(a["meter"] == m) & a["to"].isin(ACTIVE) & ~a["from"].isin(ACTIVE)]
    return a["t"].iloc[0] if len(a) else None


def ack_state(m: str, level: str, now: pd.Timestamp | None = None) -> dict | None:
    """Current acknowledgement or shelving of a meter's alert.
    An acknowledgement holds until the meter returns to normal or gets worse than the level that was acknowledged."""
    if level not in ACTIVE:
        return None
    now = now or pd.Timestamp.now()
    k = eventlog.read("acks", 7)
    k = k[k["meter"] == m]
    if k.empty:
        return None
    start = episode_start(m)
    since = start if start is not None else now - pd.Timedelta(hours=24)
    for r in k.itertuples(index=False):                   # newest first; the latest decision wins
        if r.action == "undo":
            return None
        if r.action == "shelve" and pd.to_datetime(r.until, errors="coerce") > now:
            return {"kind": "shelve", **r._asdict()}
        if r.action == "ack" and r.t >= since and al.LEVEL_ORDER[level] >= al.LEVEL_ORDER.get(r.level, 4):
            return {"kind": "ack", **r._asdict()}
    return None


def action_steps(info: dict) -> list[str]:
    """Suggested checks for this alert, from the hard limits and likely causes (texts in i18n)."""
    keys = [h.split(":")[0].replace("hard_", "act_") for h in info["hard"]]
    keys += [c.split(":")[0].replace("cause_", "act_") for c in info["causes"]]
    return list(dict.fromkeys(keys)) or ["act_default"]


def live_values(ds: DataSource, lang: str) -> dict:
    """Meter -> small grid with its readings (mean of the last 60 s), for the rows of the Status page."""
    lm, seen, names = ds.latest_minute(), ds.last_seen(), ds.meter_names()
    now = pd.Timestamp.now(tz=TZ)
    F = lambda v, nd=0: fmt(v, nd, lang=lang)
    out = {}
    for m in METERS:
        row = lm.loc[m] if m in lm.index else pd.Series(dtype=float)
        g = lambda s: row.get(s) if s in row.index else None
        seen_t = seen.loc[m, "t"] if m in seen.index else None
        on = seen_t is not None and (now - seen_t).total_seconds() < 300
        p = g("p_total_w")
        last = f"{seen_t:%H:%M:%S}" if seen_t is not None else "–"
        cells = [(t(lang, "col_ptot"), html.B(F(p / 1000, 2) if p is not None else "–")),
                 ("P L1 / L2 / L3 (W)", f"{F(g('p_l1_w'))} / {F(g('p_l2_w'))} / {F(g('p_l3_w'))}"),
                 ("U L1-N (V)", F(g("u_l1n_v"), 1)), ("f (Hz)", F(g("f_hz"), 2)),
                 (t(lang, "col_pf"), F(power_factor(g("p_l1_w"), g("s_l1_va")), 2)), ("THD-I L1 (%)", F(g("thd_i_l1_pct"), 1)),
                 (t(lang, "col_last"), last if on else f"{last} · {t(lang, 'st_offline')}")]
        out[m] = {"place": f"{JANITZA[m]} · {meter_name(names, m, lang)}",
                  "grid": html.Div([html.Div([html.Span(k), html.Div(v)]) for k, v in cells], className="live-grid" + ("" if on else " off"))}
    return out


def dev_table(devs: pd.DataFrame, lang: str):
    """Signals of one meter outside their normal band, with the band."""
    head = [html.Th(t(lang, k)) for k in ("sa_signal", "sa_dir", "sa_since", "sa_dur", "sa_now", "sa_exp", "sa_band")]
    body = [html.Tr([html.Td(x) for x in (SIG_LABEL.get(r.signal, r.signal), t(lang, "dev_up" if r.direction == "up" else "dev_down"),
                                          f"{pd.Timestamp(r.since):%H:%M}", f"{r.minutes} min", html.B(fmt_sig(r.signal, r.value, lang)),
                                          fmt_sig(r.signal, r.expected, lang),
                                          f"{fmt_sig(r.signal, r.lo, lang)} – {fmt_sig(r.signal, r.hi, lang)}")]) for r in devs.itertuples()]
    return html.Div(className="scroll", children=html.Table(className="t center", children=[html.Thead(html.Tr(head)), html.Tbody(body)]))


def alert_row(m: str, info: dict | None, lang: str, me: dict, open_m: str | None, live: dict | None = None):
    """One meter. live (Status page): its readings and the table of deviating signals are shown in the same row."""
    if info is None:                                      # alerts still being computed: the readings are there at once
        return html.Div(className="alert-row", children=[
            html.Div([html.Span([html.Span(m, className="mono"), html.Span(live["place"], className="place")])], className="alert-head"), live["grid"]])
    level = info["level"]
    lines = status_lines(info, lang, devs=live is None)
    st = ack_state(m, level)
    may = me["role"] in auth.ACK_ROLES
    cls = "alert-row" + (" acked" if st else (" open" if level in ACTIVE else ""))
    name = [html.Span(m, className="mono")] + ([html.Span(live["place"], className="place")] if live else [])
    kids = [html.Div([html.Span(name), html.Span(t(lang, "lvl_" + level), className=LEVEL_CHIP[level])], className="alert-head"),
            live["grid"] if live else None,
            dev_table(info["devs"], lang) if live and len(info["devs"]) else None,
            html.Ul([html.Li(x) for x in lines], className="small") if lines else None]
    if level not in ACTIVE:
        return html.Div(className=cls, children=kids)
    if st:
        when = f"{pd.Timestamp(st['t']):%d.%m. %H:%M}"
        txt = (t(lang, "ack_shelved").format(until=f"{pd.Timestamp(st['until']):%d.%m. %H:%M}", user=st["user"])
               if st["kind"] == "shelve" else
               t(lang, "ack_done").format(user=st["user"], when=when, reason=t(lang, "rsn_" + st["reason"])))
        kids.append(html.Div([html.Span("✓ " + txt), html.Span(f" – {st['note']}", className="note") if st.get("note") else None],
                             className="ack-info small"))
    sig = info["devs"]["signal"].iloc[0] if len(info["devs"]) else None
    href = f"/meter?m={m}" + (f"&sig={SIG_GROUP_OF(sig)}" if sig else "")
    kids.append(html.Details([html.Summary(t(lang, "act_title")),
                              html.Ol([html.Li(x) for k in action_steps(info)
                                       for x in re.split(r"\s*\d\)\s*", t(lang, k)) if x], className="small")], className="acts"))
    btns = [dcc.Link(t(lang, "ack_open_meter"), href=href, className="btn-s")]
    if may and not st:
        btns = [html.Button(t(lang, "ack_btn"), id={"type": "ack-btn", "meter": m}, className="btn-s btn-accent", n_clicks=0),
                html.Button(t(lang, "shelve_4h"), id={"type": "ack-sh4", "meter": m}, className="btn-s", n_clicks=0),
                html.Button(t(lang, "shelve_tom"), id={"type": "ack-shtom", "meter": m}, className="btn-s", n_clicks=0)] + btns
    elif may and st:
        btns = [html.Button(t(lang, "ack_undo"), id={"type": "ack-undo", "meter": m}, className="btn-s", n_clicks=0)] + btns
    kids.append(html.Div(btns, className="ack-btns"))
    if may and open_m == m and not st:
        kids.append(html.Div(className="ack-form", children=[
            html.Label([t(lang, "ack_reason"), dcc.Dropdown([{"label": t(lang, "rsn_" + r), "value": r} for r in ACK_REASONS],
                                                           None, id={"type": "ack-reason", "meter": m}, clearable=False)]),
            html.Label([t(lang, "ack_note"), dcc.Textarea(id={"type": "ack-note", "meter": m}, maxLength=300,
                                                         placeholder=t(lang, "ack_note_ph"), style={"width": "100%", "minHeight": "54px"})]),
            html.Div([html.Button(t(lang, "ack_save"), id={"type": "ack-save", "meter": m}, className="btn-s btn-accent", n_clicks=0),
                      html.Button(t(lang, "ack_cancel"), id={"type": "ack-cancel", "meter": m}, className="btn-s", n_clicks=0)],
                     className="ack-btns"),
            html.Div(t(lang, "ack_hint"), className="small")]))
    return html.Div(className=cls, children=kids)


def alert_panel(ds: DataSource, lang: str, open_m: str | None = None, live: bool = False):
    """One row per meter, worst first. live=True (Status page): with readings and deviating signals in the row."""
    st = ds.alert_state(wait=3.0)
    vals = live_values(ds, lang) if live else {}
    if st is PENDING or not st:
        return [alert_row(m, None, lang, {}, None, v) for m, v in vals.items()] + [html.Div(tx(lang, "preparing"), className="empty")]
    me = auth.current()
    rows = [alert_row(m, info, lang, me, open_m, vals.get(m))
            for m, info in sorted(st["status"].items(), key=lambda kv: (al.LEVEL_ORDER[kv[1]["level"]], kv[0]))]
    learning = [m for m, i in st["status"].items() if i["level"] == "learning"] if live else []
    if learning:
        rows.append(html.P(t(lang, "sa_learning").format(", ".join(learning), al.MIN_DAYS), className="small"))
    return rows + [html.P(t(lang, "alert_computed").format(f"{st['computed']:%H:%M}"), className="small")]


def page_overview(ds: DataSource, lang: str):
    c = pal()
    last = ds.last_time()
    day = last.date()
    lm = ds.latest_minute()
    seen = ds.last_seen()
    names = ds.meter_names()
    F = lambda v, nd=0: fmt(v, nd, lang=lang)

    reporting = sum(1 for m in METERS if m in seen.index and (last - seen.loc[m, "t"]).total_seconds() < 900)
    p_now = lm["p_total_w"].sum() / 1000 if "p_total_w" in lm else None
    e_today = ds.energy_day_kwh(day).sum()
    today = ds.total_power_day(day)
    peak_v = today.max() if len(today) else None
    peak_t = today.idxmax().strftime("%H:%M") if len(today) else "–"
    bl = ds.base_load(day)
    base = bl.sum() if len(bl) == len(METERS) else None   # no data last night (or a meter missing) -> "–", not 0.0
    compl = ds.completeness_day(day)
    u = ds.series_10min(["u_l1n_v", "u_l2n_v", "u_l3n_v"], METERS, dt.datetime.combine(day, dt.time(0), TZ), last + dt.timedelta(minutes=1))

    # comparison: same weekday last week, else yesterday
    cmp_day, cmp_lbl = day - dt.timedelta(days=7), t(lang, "last_week")
    cmp = ds.total_power_day(cmp_day)
    if cmp.empty:
        cmp_day, cmp_lbl = day - dt.timedelta(days=1), t(lang, "yesterday")
        cmp = ds.total_power_day(cmp_day)

    chips = [html.Span(f"{reporting} {t(lang, 'reporting')}", className="chip ok" if reporting == 5 else "chip warn")]
    live = ds.live_last()
    lp = ds.live_power_kw()
    if lp is not None:
        p_now = lp["kw"]                          # same value the 10-s refresh shows, so the tile does not jump
    if not live:                                  # the data delay itself is shown once, in the header
        chips.append(html.Span(t(lang, "no_live"), className="chip warn"))
    peak_note = (f"{'Höchster 1-min-Wert, um' if lang == 'de' else 'Highest 1-min value, at'} {peak_t}") if len(today) else "–"
    kpis = html.Section(className="kpis", children=[
        html.Div(id="ov-pnow", style={"display": "contents"},
                 children=power_kpi(lang, p_now) if lp is not None else kpi(t(lang, "k_power"), F(p_now, 1), "kW", t(lang, "k_power_note"))),
        kpi(t(lang, "k_energy"), F(e_today, 0), "kWh", t(lang, "k_energy_note")),
        kpi(t(lang, "k_peak"), F(peak_v, 1), "kW", peak_note),
        kpi(t(lang, "k_base"), F(base, 1), "kW", t(lang, "k_base_note")),
        kpi(t(lang, "k_compl"), F(compl.mean() * 100 if len(compl) else None, 1), "%", t(lang, "k_compl_note")),
        kpi(t(lang, "k_pq"), f"{F(u['min'].min(), 0)}–{F(u['max'].max(), 0)}" if len(u) else "–", "V", t(lang, "k_pq_note")),
    ])

    # power chart: total or one phase, today vs same day last week, with the normal band (filled by a callback)
    chart = card(t(lang, "chart_title"), [
        dcc.RadioItems(id="ov-phase", options=[{"label": t(lang, "ph_total"), "value": "total"}] +
                       [{"label": p.upper(), "value": p} for p in ("l1", "l2", "l3")], value="total", inline=True,
                       persistence=True, persistence_type="local", className="seg",
                       inputStyle={"marginRight": "6px"}, labelStyle={"marginRight": "16px"}),
        html.Div(className="chart", children=dcc.Loading(dcc.Graph(id="ov-chart", config={"displaylogo": False, "responsive": True}),
                                                         color=ACCENT))], why=t(lang, "chart_why"))
    compare = overview_compare(ds, lang, last)

    # side: action required (smart alerts) + data quality + maintenance hints
    health_rows = []
    for m in METERS:
        v = compl.get(m)
        pct = 0 if v is None or pd.isna(v) else v * 100
        health_rows.append(html.Div(className="health-row", children=[
            html.Span(m, className="mono"), html.Div(className="bar", children=html.Span(style={"width": f"{pct:.1f}%",
                                                     "background": c["l1"] if pct >= 99 else (ACCENT if pct >= 95 else c["bad"])})),
            html.Span(f"{F(pct, 1)} %" if v is not None and pd.notna(v) else "–", style={"textAlign": "right"})]))
    side = html.Section(className="card side", children=[
        html.Div(className="card-head", children=[html.H2(t(lang, "attention"))]),
        html.P(t(lang, "alerts_why"), className="why"),
        html.Div(id="alert-panel", className="alert-list", children=alert_panel(ds, lang)),
        html.Details([html.Summary(t(lang, "alert_how_t")), html.Ol([html.Li(t(lang, k)) for k in ("ah1", "ah2", "ah3", "ah4")],
                                                                     className="small", style={"paddingLeft": "18px"})]),
        html.H3(t(lang, "data_health")), *health_rows,
        html.H3(t(lang, "maint")), html.Div(t(lang, "maint_empty"), className="empty"),
    ])

    return [html.Div(className="row", children=[html.Div([html.Nav(t(lang, "ov_crumb"), className="crumb"),
                                                          html.H1(t(lang, "ov_title")),
                                                          html.P(t(lang, "ov_intro"), className="intro")]),
                                                html.Div(chips, className="chips")]),
            kpis, html.Div(className="ovgrid", children=[html.Div(className="ovleft", children=[chart, compare]), side]),
            dcc.Interval(id="ov-fast", interval=LIVE_REFRESH_MS)]


# =============================================================================================
def page_meter(ds: DataSource, lang: str):
    names = ds.meter_names()
    opts = [{"label": f"{m} · {JANITZA[m]} · {meter_name(names, m, lang)}", "value": m} for m in METERS]
    de = lang == "de"
    rng = [{"label": l, "value": v} for v, l in [("15m", "15 min (1 s, live)"), ("1h", "1 h (1 s)"), ("6h", "6 h (1 s)"),
                                                  ("24h", "24 h (1 min)"), ("7d", "7 Tage (1 min)" if de else "7 days (1 min)"),
                                                  ("all", "alles (10 min)" if de else "all (10 min)")]]
    sig = [{"label": (de_l if de else en), "value": k} for k, (en, de_l, _) in SIGNAL_GROUPS.items()]
    return [html.Div(className="row", children=[html.Div([html.Nav("Campus › " + t(lang, "nav_meter"), className="crumb"),
                                                          html.H1(t(lang, "md_title")),
                                                          html.P(t(lang, "md_intro"), className="intro")])]),
            html.Div(className="controls", children=[
                html.Label([t(lang, "meter"), dcc.Dropdown(opts, METERS[0], id="md-meter", clearable=False, style={"minWidth": "340px"})]),
                html.Label([t(lang, "range"), dcc.Dropdown(rng, "1h", id="md-range", clearable=False, style={"minWidth": "180px"})]),
                html.Label([t(lang, "signal"), dcc.Dropdown(sig, "p", id="md-signal", clearable=False, style={"minWidth": "240px"})]),
            ]),
            dcc.Loading(html.Div(id="md-body"), color=ACCENT, target_components={"md-body": "children"})]


def next_view_end(cur: str | None, button: str, hours: float, last: dt.datetime) -> str | None:
    """End of the visible window after Back / Forward (half a window each) or Live. None = follow the newest reading."""
    if button == "ts-live":
        return None
    step = dt.timedelta(hours=hours / 2)
    end = (pd.Timestamp(cur).to_pydatetime() if cur else last) + (step if button == "ts-fwd" else -step)
    return None if end >= last - LIVE_SNAP else end.isoformat()


LIVE_SNAP = dt.timedelta(seconds=90)                  # new readings arrive about once a minute: this close = live


def drag_result(moved: dict | None, hours: float, last: dt.datetime) -> str | None:
    """What the user did with the mouse, from Plotly's relayoutData: None = nothing about time, "live" = dragged to the
    newest reading or double-clicked, "hold" = zoomed, else the new end of the window (dragged back in time)."""
    moved = moved or {}
    if moved.get("xaxis.autorange"):
        return "live"
    a, b = moved.get("xaxis.range[0]"), moved.get("xaxis.range[1]")
    if a is None and isinstance(moved.get("xaxis.range"), list):
        a, b = moved["xaxis.range"]
    if a is None or b is None:
        return None
    a, b = pd.Timestamp(a).tz_localize(None), pd.Timestamp(b).tz_localize(None)
    win = dt.timedelta(hours=hours)
    if abs((b - a) - (win + win / 60)) > win * 0.02:
        return "hold"
    end = (b - win / 60).tz_localize(TZ).to_pydatetime()
    return "live" if end >= last - LIVE_SNAP else end.isoformat()


def ts_figure(ds: DataSource, lang: str, meter: str, rng: str, group: str, view_end: str | None = None, rev: int = 0):
    """Time series of Meter detail -> (figure, resolution note, state text).
    view_end None: the window ends at the newest reading and moves on with it. Otherwise it stands still, ending there.
    More than the visible window is loaded, so the curve can be dragged. uirevision: a drag or zoom by the user survives
    a redraw with the same time range; a new `rev` (button, drag) gives the view back to us."""
    c = pal()
    last = ds.last_time()
    hours, res = RANGES[rng]
    win = dt.timedelta(hours=hours)
    x1 = pd.Timestamp(view_end).to_pydatetime() if view_end else last
    x0 = x1 - win
    extra = win if hours <= 1 else win / 2 if hours <= 24 else dt.timedelta(0)
    start, end = x0 - extra, x1 + (extra if view_end else dt.timedelta(minutes=1))
    end = min(end, last + dt.timedelta(minutes=1))
    en_lbl, de_lbl, signals = SIGNAL_GROUPS[group]
    f = fig_base(340)
    if res == "1s":
        df = ds.series_1s(signals, meter, start, end)
        for s_, g in df.groupby("signal"):
            f.add_scatter(x=g["t"], y=g["value"], name=phase_name(s_), mode="lines", line=dict(color=phase_color(phase_of(s_)), width=1.4))
        note = t(lang, "res_note_1s")
    else:
        df = (ds.series_1min if res == "1min" else ds.series_10min)(signals, [meter], start, end)
        for s_, g in df.groupby("signal"):
            col = phase_color(phase_of(s_))
            f.add_scatter(x=g["t"], y=g["max"], mode="lines", line=dict(width=0), showlegend=False, hoverinfo="skip")
            f.add_scatter(x=g["t"], y=g["min"], mode="lines", line=dict(width=0), fill="tonexty",
                          fillcolor=c["band"], showlegend=False, hoverinfo="skip")
            f.add_scatter(x=g["t"], y=g["avg"], name=phase_name(s_), mode="lines", line=dict(color=col, width=1.6))
        note = t(lang, "res_note_1m") if res == "1min" else "10 min"
    time_axis(f, lang, x0, x1 + dt.timedelta(seconds=1))
    if rng != "all":
        f.update_xaxes(range=[f"{x0:%Y-%m-%d %H:%M:%S}", f"{x1 + win / 60:%Y-%m-%d %H:%M:%S}"])
    f.update_xaxes(showspikes=True, spikemode="across", spikesnap="cursor", spikethickness=1, spikedash="dot", spikecolor=c["ink3"])
    f.update_yaxes(title_text=de_lbl if lang == "de" else en_lbl, fixedrange=True)
    f.update_layout(dragmode="pan", uirevision=f"{meter}|{rng}|{group}|{rev}")
    state = t(lang, "ts_paused").format(f"{x1:%d.%m. %H:%M:%S}") if view_end else t(lang, "ts_follow").format(f"{last:%H:%M:%S}")
    return f, note, state


def meter_detail_body(ds: DataSource, lang: str, meter: str, rng: str, group: str):
    c = pal()
    last = ds.last_time()
    hours, res = RANGES[rng]
    start = last - dt.timedelta(hours=hours)
    end = last + dt.timedelta(minutes=1)
    en_lbl, de_lbl, signals = SIGNAL_GROUPS[group]
    lbl = de_lbl if lang == "de" else en_lbl

    # phase table: quantity | unit | L1 | L2 | L3 | N / total
    lm = ds.latest_minute()
    row = lm.loc[meter] if meter in lm.index else pd.Series(dtype=float)
    def v(s, nd):
        return fmt(row.get(s), nd, lang=lang) if s in row.index else "–"
    rows = [("q_ul", "V", "u_{p}n_v", 1, None), ("q_i", "A", "i_{p}_a", 2, ("i_n_a", 2)), ("q_p", "W", "p_{p}_w", 0, ("p_total_w", 0)),
            ("q_q", "var", "q_{p}_var", 0, ("q_total_var", 0)), ("q_s", "VA", "s_{p}_va", 0, ("s_total_va", 0)),
            ("q_thdu", "%", "thd_u_{p}_pct", 2, None), ("q_thdi", "%", "thd_i_{p}_pct", 1, None)]
    head = html.Tr([html.Th(t(lang, "col_qty")), html.Th(t(lang, "col_unit")), html.Th("L1"), html.Th("L2"), html.Th("L3"),
                    html.Th("N / " + ("gesamt" if lang == "de" else "total"))])
    trs = []
    for key, unit, pat, nd, tot in rows:
        trs.append(html.Tr([html.Td(t(lang, key)), html.Td(unit, className="small")] +
                           [html.Td(v(pat.format(p=p), nd)) for p in ("l1", "l2", "l3")] +
                           [html.Td(html.B(v(*tot)) if tot else "–")]))
    pf = lambda p, s_: fmt(power_factor(row.get(p) if p in row.index else None, row.get(s_) if s_ in row.index else None), 2, lang=lang)
    trs.insert(5, html.Tr([html.Td(t(lang, "q_pf")), html.Td("–", className="small")] +
                          [html.Td(pf(f"p_{p}_w", f"s_{p}_va")) for p in ("l1", "l2", "l3")] + [html.Td(html.B(pf("p_total_w", "s_total_va")))]))
    trs.insert(6, html.Tr([html.Td(t(lang, "q_cosphi")), html.Td("–", className="small")] +
                          [html.Td(v(f"cosphi_{p}", 3)) for p in ("l1", "l2", "l3")] + [html.Td("–")]))
    trs.append(html.Tr([html.Td(t(lang, "q_f")), html.Td("Hz", className="small"), html.Td("–"), html.Td("–"), html.Td("–"),
                        html.Td(html.B(v("f_hz", 2)))]))
    phase_card = card(t(lang, "phase_table"), [html.Div(className="scroll", children=html.Table(
        className="t", children=[html.Thead(head), html.Tbody(trs)]))], why=t(lang, "phase_why"))

    # time series: follows the newest reading, can be moved back and forward (callback live_chart)
    f, note, state = ts_figure(ds, lang, meter, rng, group)
    btn = lambda key, sym: html.Button([sym, " ", t(lang, key)] if key != "ts_fwd" else [t(lang, key), " ", sym],
                                       id=key.replace("_", "-"), className="btn-s", n_clicks=0)
    ts_card = card(f"{t(lang, 'ts_chart')}: {lbl} · {meter}", [
        html.Div(className="ts-bar", children=[btn("ts_back", "◀"), btn("ts_fwd", "▶"), btn("ts_live", "●"),
                                               html.Span(state, id="md-state", className="small")]),
        html.Div(className="chart", children=dcc.Graph(id="md-chart", figure=f, style={"width": "100%"}, config={
            "displaylogo": False, "responsive": True, "modeBarButtonsToRemove": ["select2d", "lasso2d", "autoScale2d"]})),
        html.P(t(lang, "ts_hint"), className="small"),
        dcc.Store(id="md-view", data={"end": None, "rev": 0}), dcc.Store(id="md-ver", data=ds.live.version()),
        dcc.Interval(id="md-fast", interval=LIVE_REFRESH_MS)], right=note, cls="card span2", why=t(lang, "ts_why"))

    # harmonics
    h = ds.harmonics_latest(meter)
    hu, hi = fig_base(280), fig_base(280)
    when = ""
    if len(h):
        when = f"{h['t'].iloc[0]:%d.%m.%Y %H:%M}"
        u = h[h.kind == "u"]
        for p in ("l1", "l2", "l3"):
            up = u[u.phase == p].set_index("order")["avg"]
            if 1 in up.index and up[1]:
                pct = (up / up[1] * 100).drop(1, errors="ignore")
                pct = pct[pct.index <= 25]
                hu.add_bar(x=pct.index, y=pct.values, name=p.upper(), marker_color=phase_color(p))
        hu.add_scatter(x=list(HARMONIC_LIMITS), y=list(HARMONIC_LIMITS.values()), mode="markers", name=t(lang, "limit"),
                       marker=dict(symbol="line-ew-open", size=18, color=c["bad"], line=dict(width=2)))
        hu.update_layout(barmode="group", hovermode="x")
        i = h[(h.kind == "i") & (h.order > 1)]
        for p in ("l1", "l2", "l3", "n"):
            ip = i[i.phase == p].sort_values("order")
            if len(ip):
                hi.add_bar(x=ip["order"], y=ip["avg"], name=p.upper(), marker_color=phase_color(p))
        hi.update_layout(barmode="group", hovermode="x")
    hu.update_yaxes(title_text=t(lang, "ax_pct_fund"), type="log")
    hu.update_xaxes(dtick=1, title_text=t(lang, "ax_order"))
    hi.update_xaxes(dtick=2, tick0=1, title_text=t(lang, "ax_order"))
    hi.update_yaxes(title_text=t(lang, "ax_amp"))
    harm_u = card(t(lang, "harm_u"), [graph(hu)], right=when, cls="card span2", why=t(lang, "harmu_why"))
    harm_i = card(t(lang, "harm_i"), [graph(hi), harmonic_summary(h, lang)], right=when, why=t(lang, "harmi_why"))

    # this week vs last week (10 min, total P), drawn on this week's dates
    wk = ds.series_10min(["p_total_w"], [meter], last - dt.timedelta(days=14), end)
    fw = fig_base(280)
    if len(wk):
        cut = last - dt.timedelta(days=7)
        for name, part, col, shift in ((t(lang, "prev_week"), wk[wk.t < cut], c["lastwk"], 7), (t(lang, "this_week"), wk[wk.t >= cut], c["today"], 0)):
            if len(part):
                fw.add_scatter(x=part["t"] + dt.timedelta(days=shift), y=part["avg"] / 1000, name=name, mode="lines",
                               line=dict(width=2, color=col), hovertemplate="%{y:.2f} kW<extra></extra>")
    time_axis(fw, lang, last - dt.timedelta(days=7), end)
    fw.update_yaxes(title_text=t(lang, "ax_kw"), rangemode="tozero")
    week_card = card(t(lang, "week_cmp"), [graph(fw)], cls="card span2", why=t(lang, "week_why"))

    return html.Div(className="grid2 eq", children=[ts_card, phase_card, harm_i, week_card, harm_u])


TRIPLEN = (3, 9, 15, 21)


def harmonic_summary(h: pd.DataFrame, lang: str):
    """Per phase in A: fundamental, all harmonics together (RMS), the largest order, the triplen part.
    Judging in A, not %, avoids false alarms at small currents; triplens add up in the neutral."""
    if not len(h):
        return html.Div()
    i = h[h.kind == "i"]
    F = lambda v, nd=2: fmt(v, nd, lang=lang)
    rows, n_trip = [], None
    for p in ("l1", "l2", "l3", "n"):
        ip = i[i.phase == p].set_index("order")["avg"]
        if not len(ip):
            continue
        hh = ip[ip.index > 1]
        h_rms = float((hh ** 2).sum() ** 0.5) if len(hh) else None
        trip = float((ip.reindex(TRIPLEN).fillna(0) ** 2).sum() ** 0.5)
        top = hh.idxmax() if len(hh) and hh.max() > 0 else None
        if p == "n":
            n_trip = trip
        rows.append(html.Tr([html.Td(p.upper()), html.Td(F(ip.get(1))), html.Td(html.B(F(h_rms))),
                             html.Td(f"{top}. · {F(hh[top])} A" if top is not None else "–"), html.Td(F(trip))]))
    head = html.Tr([html.Th(""), html.Th(t(lang, "hs_fund")), html.Th(t(lang, "hs_rms")), html.Th(t(lang, "hs_top")),
                    html.Th(t(lang, "hs_trip"))])
    note = t(lang, "hs_note")
    if n_trip is not None and n_trip >= 0.5:
        note = t(lang, "hs_neutral").format(F(n_trip)) + " " + note
    return html.Div(className="hsum", children=[
        html.H3(t(lang, "hs_title")),
        html.Div(className="scroll", children=html.Table(className="t", children=[html.Thead(head), html.Tbody(rows)])),
        html.P(note, className="small")])


# =============================================================================================
EN_KEEP = ["voltage_95", "voltage_100", "frequency_995", "unbalance", "thd_u_meter", "thd_u_h2_40", "harmonic_h05", "harmonic_h15"]
EN_LABELS = {"voltage_95": "U 95 % (V)", "voltage_100": "U 100 % (V)", "frequency_995": "f (Hz)",
             "unbalance": "Unbal. (%)", "thd_u_meter": "THD-U (%)", "thd_u_h2_40": "THD-U h2–40 (%)",
             "harmonic_h05": "h5 (%)", "harmonic_h15": "h15 (%)"}


def en_weeks(en: dict | None) -> list[dt.date]:
    """All weeks (their Mondays) in the EN 50160 summary, newest first."""
    if not en or en is PENDING or not len(en["summary"]):
        return []
    return sorted({pd.Timestamp(w).date() for w in en["summary"]["week_start"]}, reverse=True)


def en_week(ds: DataSource, en: dict | None = None, which: str | dt.date = "complete") -> dict | None:
    """One week of the EN 50160 summary, ready for the table and the report: by default the last complete week
    (data.pick_week), with which="current" the running week, with a date the week that starts on that Monday.

    Every cell shows the worst-phase 95th percentile, except U 100 %: there the lowest and highest 10-min mean
    of the week count (limits 195.5–253 V), so that cell shows min–max from the 10-min values."""
    en = en or ds.en50160()
    if not en or en is PENDING or not len(en["summary"]):
        return None
    s = en["summary"]
    if isinstance(which, dt.date):
        if which not in en_weeks(en):
            return None
        week = which
    else:
        week = pick_week(s["week_start"], dt.datetime.now(TZ).date(), which)
    s = s[(pd.to_datetime(s["week_start"]).dt.date == week) & s.param.isin(EN_KEEP)]
    hi = en["weekly"].groupby("param")["hi"].first()
    start = dt.datetime.combine(week, dt.time(0), TZ)
    u = ds.series_10min(["u_l1n_v", "u_l2n_v", "u_l3n_v"], METERS, start, start + dt.timedelta(days=7))
    limits = {k: (f"≤ {hi.get(k):g}" if pd.notna(hi.get(k)) else "") for k in EN_KEEP}
    limits["voltage_95"], limits["voltage_100"] = "207–253", "195.5–253"
    rows = {}
    for m in METERS:
        sm = s[s.meter_id == m].set_index("param")
        cells = {}
        for k in EN_KEEP:
            if k not in sm.index:
                continue
            r = sm.loc[k]
            if k == "voltage_100":
                um = u[u.meter_id == m]["avg"]
                if not len(um):
                    continue
                lo_v, hi_v = float(um.min()), float(um.max())
                cells[k] = {"text": f"{lo_v:.1f}–{hi_v:.1f}", "value": hi_v, "low": lo_v, "verdict": r.verdict,
                            "over": hi_v > 253 or lo_v < 195.5}
            else:
                cells[k] = {"text": f"{r.p95_max:.2f}", "value": float(r.p95_max), "verdict": r.verdict,
                            "over": bool(pd.notna(hi.get(k)) and r.p95_max > hi.get(k))}
        rows[m] = {"cells": cells, "coverage": float(sm["min_coverage"].min()) if len(sm) else 0.0}
    return {"week": week, "rows": rows, "limits": limits}


EN_HEAD = {"voltage_95": ("Voltage, 95 % of the time (V)", "Spannung, 95 % der Zeit (V)"),
           "voltage_100": ("Voltage lowest–highest (V)", "Spannung niedrigste–höchste (V)"),
           "frequency_995": ("Frequency (Hz)", "Frequenz (Hz)"), "unbalance": ("Unbalance (%)", "Unsymmetrie (%)"),
           "thd_u_meter": ("THD voltage, meter (%)", "THD Spannung, Messgerät (%)"),
           "thd_u_h2_40": ("THD voltage, from harmonics h2–40 (%)", "THD Spannung, aus Oberschwingungen h2–40 (%)"),
           "harmonic_h05": ("5th harmonic (%)", "5. Oberschwingung (%)"), "harmonic_h15": ("15th harmonic (%)", "15. Oberschwingung (%)")}


def en_card(wk: dict, lang: str, label: str, report: bool):
    """EN 50160 table of one week (see en_week): values centred, verdict under each value, limits in the footer row."""
    c = pal()
    de = lang == "de"
    keep = EN_KEEP
    head = html.Tr([html.Th(t(lang, "col_meter"))] + [html.Th(EN_HEAD[k][1 if de else 0]) for k in keep] +
                   [html.Th("Abdeckung" if de else "Coverage")])
    body = []
    for m in METERS:
        r = wk["rows"][m]
        cells = [html.Td(m, className="mono")]
        for k in keep:
            cl = r["cells"].get(k)
            if cl is None:
                cells.append(html.Td("–")); continue
            txt = cl["text"].replace(".", ",") if de else cl["text"]
            cells.append(html.Td(html.Div(className="cellv", children=[
                html.Span(txt, style={"fontWeight": 700, "color": c["bad"] if cl["over"] else None}),
                html.Span(cl["verdict"], className=f"verdict v-{cl['verdict']}")])))
        cells.append(html.Td(html.B(f"{r['coverage'] * 100:.0f} %")))
        body.append(html.Tr(cells))
    foot = html.Tr([html.Td(t(lang, "limit"))] + [html.Td(wk["limits"].get(k, "")) for k in keep] + [html.Td("≥ 90 %")])
    end = wk["week"] + dt.timedelta(days=6)
    parts = [html.Div(className="scroll", children=html.Table(className="t", children=[html.Thead(head), html.Tbody(body), html.Tfoot(foot)]))]
    if report:
        parts.append(html.Div(className="btn-row", style={"justifyContent": "flex-start"}, children=[
            html.Span(t(lang, "en_report"), style={"fontWeight": 600, "alignSelf": "center"}),
            html.A("HTML / PDF", href=f"/report/en50160.html?week={wk['week']}", target="_blank", className="btn-s"),
            html.A("CSV", href=f"/report/en50160.csv?week={wk['week']}", className="btn-s")]))
    title = f"{t(lang, 'en_table')} · {wk['week']:%d.%m.}–{end:%d.%m.%Y} ({label})"
    return card(title, parts, why=t(lang, "en_how") if report else None)


def limit_share_fig(wk: dict, lang: str):
    """Worst meter's value per quantity as a share of its EN 50160 limit (100 % = at the limit)."""
    c = pal()
    de = lang == "de"
    lim = {"unbalance": 2.0, "thd_u_meter": 8.0, "harmonic_h05": 6.0, "harmonic_h15": 0.5}
    items = []
    v95 = [r["cells"]["voltage_95"]["value"] for r in wk["rows"].values() if "voltage_95" in r["cells"]]
    if v95:
        items.append(("Spannungsabweichung von 230 V" if de else "Voltage deviation from 230 V", max(abs(v - 230) for v in v95) / 23 * 100))
    fq = [r["cells"]["frequency_995"]["value"] for r in wk["rows"].values() if "frequency_995" in r["cells"]]
    if fq:
        items.append(("Frequenzabweichung" if de else "Frequency deviation", max(abs(v - 50) for v in fq) / 0.5 * 100))
    for k, L in lim.items():
        vals = [r["cells"][k]["value"] for r in wk["rows"].values() if k in r["cells"]]
        if vals:
            items.append((EN_HEAD[k][1 if de else 0].rsplit(" (", 1)[0], max(vals) / L * 100))
    f = fig_base(300)
    f.add_bar(y=[i[0] for i in items], x=[i[1] for i in items], orientation="h",
              marker_color=[c["bad"] if i[1] > 100 else c["ok"] for i in items],
              text=[f"{i[1]:.0f} %" for i in items], textposition="outside", hovertemplate="%{x:.0f} %<extra></extra>")
    f.add_vline(x=100, line=dict(color=c["bad"], width=2, dash="dash"))
    f.update_layout(hovermode="closest", showlegend=False, margin=dict(l=200, r=40, t=8, b=56))
    f.update_xaxes(title_text=t(lang, "ax_share"), range=[0, max(160, max((i[1] for i in items), default=0) * 1.15)])
    f.update_yaxes(autorange="reversed")
    return f


def page_pq(ds: DataSource, lang: str):
    c = pal()
    out = [html.Div(className="row", children=[html.Div([html.Nav("Campus › " + t(lang, "nav_pq"), className="crumb"),
                                                         html.H1(t(lang, "pq_title")),
                                                         html.P(t(lang, "pq_intro"), className="intro")])]),
           html.H2(t(lang, "pq_part1"), className="part"),
           html.P(t(lang, "pq_note"), className="why")]
    en = ds.en50160()
    if en is None:
        out.append(html.Div(t(lang, "en_missing"), className="empty"))
    elif en is PENDING:
        out.append(html.Div(tx(lang, "preparing"), className="empty"))
    else:
        wk = en_week(ds, en)                        # last complete week: the one with verdicts
        if wk:
            out.append(en_card(wk, lang, tx(lang, "wk_complete"), report=True))
            out.append(card(t(lang, "share_title"), [graph(limit_share_fig(wk, lang))], why=t(lang, "share_why")))
            out.append(card(t(lang, "fail_title"), [html.P(t(lang, "fail_text"), className="why")]))
        run = en_week(ds, en, which="current")       # running week below it, clearly marked as preliminary
        if run and (not wk or run["week"] != wk["week"]):
            out.append(en_card(run, lang, tx(lang, "wk_running"), report=False))
        ev = en["events"]
        out.append(card(t(lang, "events"), [table(ev) if len(ev) else html.Div(t(lang, "no_events"), className="empty")]))

    out.append(html.H2(t(lang, "pq_part2"), className="part"))
    out += kpi_cards(ds, lang)
    e = ds.energy_per_day()
    fe = fig_base(320)
    if len(e):
        e = e.copy()
        e["d"] = pd.to_datetime(e["day"])
        part = set(e.loc[e["minutes"] < 1380, "day"])
        for k, m in enumerate(METERS):
            g = e[e.meter_id == m].sort_values("d")
            col = METER_COLORS[getattr(_THEME, "v", "light")][k]
            for inc, gg in ((False, g[~g["day"].isin(part)]), (True, g[g["day"].isin(part)])):
                if len(gg):                         # incomplete days hatched, as a second trace without a legend entry
                    fe.add_bar(x=gg["d"], y=gg["kwh"], name=m, legendgroup=m, showlegend=not inc, marker_color=col,
                               marker_pattern_shape="/" if inc else "", hovertemplate="%{y:.1f} kWh<extra>" + m + "</extra>")
        fe.update_layout(barmode="stack", hovermode="x unified")
        fe.update_xaxes(title_text=t(lang, "ax_day"), tickformat="%a<br>%d.%m.", hoverformat="%a %d.%m.%Y", dtick=86400000)
    fe.update_yaxes(title_text=t(lang, "ax_kwh_day"))

    tot = ds.series_10min(["p_total_w"], METERS, ds.last_time() - dt.timedelta(days=28), ds.last_time() + dt.timedelta(minutes=1))
    fh = fig_base(420)
    if len(tot):
        w = tot.pivot_table(index="t", columns="meter_id", values="avg").sum(axis=1, min_count=4) / 1000
        hm = pd.DataFrame({"day": [f"{wd(x, lang)} {x:%d.%m.}" for x in w.index], "d": w.index.date, "hour": w.index.hour, "kw": w.values})
        p = hm.groupby(["d", "day", "hour"])["kw"].mean().reset_index().pivot(index="day", columns="hour", values="kw")
        order = hm.drop_duplicates("d").sort_values("d")["day"]
        p = p.reindex(order)
        fh.add_heatmap(z=p.values, x=list(p.columns), y=list(p.index), colorscale=[[0, c["heat0"]], [0.5, ACCENT], [1, "#7A2E0B"]],
                       colorbar=dict(title=dict(text="kW")), hovertemplate="%{y} %{x}:00 · %{z:.1f} kW<extra></extra>")
        fh.update_layout(hovermode="closest")
    fh.update_xaxes(dtick=2, title_text=t(lang, "ax_hour"))
    fh.update_yaxes(title_text=t(lang, "ax_day"))
    out.append(card(t(lang, "energy_days"), [graph(fe)], why=t(lang, "energy_why")))
    out.append(card(t(lang, "heatmap"), [graph(fh)], why=t(lang, "heat_why")))
    return out


STATUS_CLS = {"normal": "v-PASS", "watch": "v-WATCH", "check": "v-FAIL", "learning": "v-NO_DATA", "gone": "v-WATCH"}


def grid_table(lang: str, head, rows):
    """Centered table; head = i18n keys."""
    return html.Div(className="scroll", children=html.Table(className="t center", children=[
        html.Thead(html.Tr([html.Th(t(lang, h)) for h in head])), html.Tbody([html.Tr([html.Td(x) for x in y]) for y in rows])]))


def badge(lang: str, status: str):
    return html.Span(t(lang, "mt_" + status), className="verdict " + STATUS_CLS[status])


def nilm_fig(runs: pd.DataFrame, lang: str, start, end):
    """One row per meter, one line per run, coloured by guessed load type."""
    c = pal()
    col = {"heater": c["today"], "lights": c["l3"], "projector": c["ink"]}
    f = fig_base(330)
    row = {m: len(METERS) - 1 - i for i, m in enumerate(METERS)}
    shift = {"heater": 0.22, "lights": 0.0, "projector": -0.22}       # types side by side, not on top of each other
    for typ in ("heater", "lights", "projector"):
        x, y, tip = [], [], []
        for r in runs[runs["type"] == typ].itertuples():
            yy = row[r.meter] + shift[typ]
            txt = f"{r.meter} {r.phases} · {t(lang, 'nl_' + typ)} · {fmt(r.w, 0, lang=lang)} W · {fmt(r.minutes, 1, lang=lang)} min"
            x += [r.on, r.off, None]
            y += [yy, yy, None]
            tip += [txt, txt, ""]
        f.add_scatter(x=x, y=y, mode="lines+markers", name=t(lang, "nl_" + typ), line=dict(color=col[typ], width=5),
                      marker=dict(size=8, color=col[typ], symbol="square"), text=tip, hovertemplate="%{text}<extra></extra>")
    time_axis(f, lang, start, end)
    f.update_xaxes(range=[start, end])
    f.update_yaxes(tickmode="array", tickvals=list(row.values()), ticktext=list(row), range=[-0.6, len(METERS) - 0.4])
    f.update_layout(hovermode="closest")
    return f


def repeat_fig(loads: list[dict], lang: str):
    """Run time per day of every repeating load, with its normal range as a band."""
    f = fig_base(320)
    cols = METER_COLORS[getattr(_THEME, "v", "light")]
    for k, x in enumerate(loads):
        d, p, col = x["daily"], x["parts"]["sec"], cols[k % len(cols)]
        name = f"{x['meter']} {x['phases']}"
        days = [pd.Timestamp(v) for v in d.index]
        if p["low"] is not None:
            f.add_scatter(x=[days[0], days[-1], days[-1], days[0]], y=[p["low"], p["low"], p["high"], p["high"]], mode="lines",
                          line=dict(width=0), fill="toself", fillcolor=col, opacity=0.13, hoverinfo="skip", showlegend=False, legendgroup=name)
        f.add_scatter(x=days, y=d["sec"], mode="lines+markers", name=name, legendgroup=name, line=dict(color=col, width=2),
                      marker=dict(size=7), hovertemplate="%{y:.0f} s<extra>" + name + "</extra>")
    f.update_xaxes(title_text=t(lang, "ax_day"), tickformat="%d.%m.", hoverformat="%a %d.%m.%Y")
    f.update_yaxes(title_text=t(lang, "mt_sec"), rangemode="tozero")
    return f


def maintenance_cards(ds: DataSource, lang: str) -> list:
    F = lambda v, nd=0: fmt(v, nd, lang=lang)
    runs = daily.all_runs()
    done = daily.ready_days()
    loads = daily.repeating_loads(runs, done[-1] if done else None)
    rng = lambda p, nd=0: "–" if p["low"] is None else f"{F(p['low'], nd)}–{F(p['high'], nd)}"
    rows = [(x["meter"], x["phases"], F(x["w"]), badge(lang, x["status"]), F(x["parts"]["sec"]["last"]), rng(x["parts"]["sec"]),
             F(x["gap"], 1), F(x["runs"]), F(x["hours"], 1), f"{x['last']:%d.%m. %H:%M}") for x in loads]
    out = [card(t(lang, "mt_loads"), [
        grid_table(lang, ("nl_meter", "nl_phase", "nl_w", "mt_status", "mt_sec_last", "mt_sec_range", "mt_gap", "mt_runs", "mt_hours", "nl_last"), rows)
        if rows else html.Div(t(lang, "mt_none"), className="empty")], why=t(lang, "mt_loads_why"))]
    if rows:
        out.append(card(t(lang, "mt_trend"), [graph(repeat_fig(loads, lang))], why=t(lang, "mt_trend_why")))
    n = daily.night_use(ds.night_table())
    rows = [(x["meter"], F(x["last"]), F(x["normal"]), "–" if x["high"] is None else F(x["high"]), badge(lang, x["status"]),
             F(x["days_out"]) if x["days_out"] else "–") for x in n]
    out.append(card(t(lang, "mt_night"), [grid_table(lang, ("nl_meter", "mt_night_last", "mt_night_normal", "mt_night_high", "mt_status", "mt_days_out"), rows)
                                          if rows else html.Div(t(lang, "no_data"), className="empty")], why=t(lang, "mt_night_why")))
    out.append(html.P(t(lang, "mt_rule"), className="why"))
    return out


def nilm_day_body(day, lang: str) -> list:
    """Everything the analysis found on one day."""
    res = daily.load_day(str(day)[:10]) if day else None
    if not res:
        return [html.Div(t(lang, "nl_no_day"), className="empty")]
    F = lambda v, nd=0: fmt(v, nd, lang=lang)
    d0 = pd.Timestamp(res["day"])
    r = daily.all_runs([d0.date()])
    out = []
    low = [f"{m} {F(c * 100)} %" for m, c in res["cover"].items() if c < daily.MIN_COVER]
    if low:
        out.append(html.Div(t(lang, "nl_cover") + " " + ", ".join(low), className="empty"))
    out.append(card(f"{t(lang, 'nl_time')} · {wd(d0, lang)} {d0:%d.%m.%Y}", [graph(nilm_fig(r, lang, d0, d0 + pd.Timedelta(days=1)))],
                    why=t(lang, "nl_time_why")))
    rows = []
    for m in METERS:
        for typ in devices.TYPES:
            g = r[(r["meter"] == m) & (r["type"] == typ)]
            n = res["steps"].get(m, {}).get(typ, 0)
            if len(g) or n:
                rows.append((m, t(lang, "nl_" + typ), F(n), F(len(g)), F(g["minutes"].sum()), F(g["kwh"].sum(), 2)))
    out.append(card(t(lang, "nl_sum"), [grid_table(lang, ("nl_meter", "nl_type", "nl_steps", "nl_runs", "nl_on", "nl_kwh"), rows)], why=t(lang, "nl_sum_why")))
    rows = [(x["meter"], x["phases"], F(x["w"]), F(x["times"]), x["last"][11:16]) for x in sorted(res["again"], key=lambda x: -x["times"])]
    out.append(card(t(lang, "nl_again"), [grid_table(lang, ("nl_meter", "nl_phase", "nl_w", "nl_times", "nl_last"), rows) if rows
                                          else html.Div(t(lang, "nl_again_none"), className="empty")], why=t(lang, "nl_again_why")))
    sure = lambda x: "–" if x.type == "unknown" else t(lang, "nl_likely" if x.sure else "nl_possible")
    loads = daily.repeating_loads(daily.all_runs())

    def in_range(x):
        k = daily.run_in_range(x, loads)
        return "–" if k is None else html.Span(t(lang, "nl_rg_" + k), className="verdict " + {"in": "v-PASS", "out": "v-WATCH", "learning": "v-NO_DATA"}[k])

    rows = [(f"{x.on:%H:%M:%S}", f"{x.off:%H:%M:%S}", x.meter, x.phases, t(lang, "nl_" + x.type), sure(x), F(x.w), F(x.minutes, 1), in_range(x))
            for x in r.sort_values("on").itertuples()]
    out.append(card(t(lang, "nl_list"), [grid_table(lang, ("nl_from", "nl_to", "nl_meter", "nl_phase", "nl_type", "nl_guess", "nl_w", "nl_on", "nl_range"), rows)], why=t(lang, "nl_list_why")))
    return out


def page_nilm(ds: DataSource, lang: str):
    ds.nilm_update()                                     # only if a complete day has no result yet; runs in the background
    out = [html.Div(className="row", children=[html.Div([html.Nav("Campus › " + t(lang, "nav_nilm"), className="crumb"),
                                                         html.H1(t(lang, "nilm_title")),
                                                         html.P(t(lang, "nilm_text"), className="intro")]),
                                               html.Span(t(lang, "nl_chip"), className="status-chip")])]
    done, todo = daily.ready_days(), len(daily.missing_days(ds.recorded_days()))
    if todo:
        out.append(html.Div(t(lang, "nl_todo").format(a=len(done), b=todo), className="empty"))
    if done:
        out += [html.H2(t(lang, "mt_part"), className="part"), *maintenance_cards(ds, lang),
                html.H2(t(lang, "nl_part"), className="part"),
                html.Div(className="nilm-day", children=[html.Label(t(lang, "nl_day"), htmlFor="nilm-day"), dcc.DatePickerSingle(id="nilm-day", date=str(done[-1]), min_date_allowed=str(done[0]),
                                                                         max_date_allowed=str(done[-1]), display_format="DD.MM.YYYY", first_day_of_week=1)]),
                html.Div(nilm_day_body(done[-1], lang), id="nilm-body", className="stack")]
    m = devices.load_model()
    out.append(html.H2(t(lang, "nl_part3"), className="part"))
    if m and m.get("scores"):
        q = m["scores"]
        why = t(lang, "nl_model_why").format(a=q["place"][0], b=q["place"][1], c=q["day"][0], d=q["day"][1])
        out.append(card(t(lang, "nl_model"), [
            grid_table(lang, ("nl_true", "nl_heater", "nl_lights", "nl_projector"), [(t(lang, "nl_" + k), *v) for k, v in q["matrix"].items()]),
            html.P(t(lang, "nl_model_note"), className="small")], why=why))
    out.append(card(t(lang, "nl_how"), [html.Ol([html.Li(t(lang, k)) for k in ("nl_h1", "nl_h2", "nl_h3", "nl_h4", "nl_h5")],
                                                className="why", style={"paddingLeft": "20px"})]))
    return out


def kpi_cards(ds: DataSource, lang: str) -> list:
    """Energy KPIs per meter: last 7 complete days, change against the 7 days before."""
    k = ds.energy_kpis()
    if k is None or not len(k[0]):
        return [card(t(lang, "kp_title"), [html.Div(t(lang, "kp_none"), className="empty")])]
    now, before, end = k
    F = lambda v, nd=0: fmt(v, nd, lang=lang)

    def cell(m, key, nd=0):
        v = now.loc[m].get(key)
        o = before.loc[m].get(key) if m in before.index else None
        if v is None or pd.isna(v) or o is None or pd.isna(o) or not o:
            return F(v, nd)
        d = round((v - o) / o * 100)
        return [F(v, nd), html.Br(), html.Span(f"{'+' if d > 0 else '±' if d == 0 else ''}{F(d)} %", className="small")]

    rows = []
    for m in [*METERS, "all"]:
        if m in now.index:
            r = now.loc[m]
            rows.append((t(lang, "kp_all") if m == "all" else m, cell(m, "kwh_work"), cell(m, "kwh_off"), cell(m, "base_w"), F(r["base_share"]),
                         cell(m, "peak_kw", 1), f"{wd(r['peak_t'], lang)} {r['peak_t']:%H:%M}", F(r["load_factor"]), f"{r['phase']}: {F(r['phase_max'])}"))
    a, b = end - dt.timedelta(days=7), end - dt.timedelta(days=1)
    return [card(t(lang, "kp_title"), [grid_table(lang, ("nl_meter", "kp_work", "kp_off", "kp_base", "kp_share", "kp_peak", "kp_when", "kp_lf", "kp_phase"), rows),
                                       html.Ul([html.Li(t(lang, x)) for x in ("kp_n1", "kp_n2", "kp_n3", "kp_n4")], className="why")],
                 right=f"{a:%d.%m.}–{b:%d.%m.%Y}", why=t(lang, "kp_why"))]


def forecast_cards(ds: DataSource, lang: str) -> list:
    """Tomorrow's hourly energy from baselines A and B, today so far vs B, and how good both were last week."""
    c = pal()
    F = lambda v, nd=0: fmt(v, nd, lang=lang)
    wide = fc.hourly_table(ds.hourly_kwh())
    if wide.empty:
        return [card(t(lang, "fc_tomorrow"), [html.Div(t(lang, "no_data"), className="empty")])]
    today = ds.last_time().date()
    tomorrow = today + dt.timedelta(days=1)
    hours = list(range(24))
    labels = [f"{h:02d}:00" for h in hours]
    dt_lbl = lambda d: f"{wd(d, lang)} {d:%d.%m.%Y} · {t(lang, 'kind_' + cal.kind(d))}"

    def fc_fig(day, actual=None):
        f = fig_base(320)
        b = fc.baseline_b(wide, day)
        a = fc.baseline_a(wide, day)
        if b is not None:
            mean, std, n = b
            if n >= 3:                                    # a spread needs a few days
                f.add_scatter(x=labels, y=(mean + std).values, mode="lines", line=dict(width=0), showlegend=False, hoverinfo="skip")
                f.add_scatter(x=labels, y=(mean - std).clip(lower=0).values, mode="lines", line=dict(width=0), fill="tonexty",
                              fillcolor=c["bandfill"], name=t(lang, "fc_unc"), hoverinfo="skip")
            f.add_scatter(x=labels, y=mean.values, name=t(lang, "fc_b").format(n=n, kind=t(lang, "kind_" + fc.days_b(wide, day)[1])),
                          line=dict(color=c["today"], width=3),
                          hovertemplate="%{y:.1f} kWh<extra></extra>")
        if a is not None:
            f.add_scatter(x=labels, y=a.values, name=t(lang, "fc_a").format(day=f"{fc.day_a(wide, day):%d.%m.}"), line=dict(color=c["lastwk"], width=2),
                          hovertemplate="%{y:.1f} kWh<extra></extra>")
        if actual is not None and len(actual.dropna()):
            f.add_bar(x=labels, y=actual.values, name=t(lang, "fc_actual"), marker_color=c["ink3"], opacity=0.45,
                      hovertemplate="%{y:.1f} kWh<extra></extra>")
        f.update_xaxes(title_text=t(lang, "ax_hour"), dtick=3)
        f.update_yaxes(title_text=t(lang, "ax_kwh_h"), rangemode="tozero")
        f.update_layout(height=360, margin=dict(l=64, r=16, t=12, b=96), legend=dict(y=-0.3, yanchor="top"))
        return f, (None if b is None else float(b[0].sum())), (None if a is None else float(a.sum()))

    f_tom, b_sum, a_sum = fc_fig(tomorrow)
    actual_today = wide.loc[today] if today in wide.index else None
    f_tod, _, _ = fc_fig(today, actual_today)
    tot = []
    if b_sum is not None:
        tot.append(f"B: {F(b_sum)} kWh")
    if a_sum is not None:
        tot.append(f"A: {F(a_sum)} kWh")
    else:
        tot.append("A: " + t(lang, "fc_no_a"))

    bt = fc.backtest(wide)
    rows = []
    for r in bt.itertuples():
        pct = lambda v: "–" if pd.isna(v) else f"{'+' if round(v, 1) > 0 else ''}{F(0.0 if round(v, 1) == 0 else v, 1)} %"
        rows.append(html.Tr([html.Td(f"{wd(r.date, lang)} {pd.Timestamp(r.date):%d.%m.}"), html.Td(t(lang, "kind_" + cal.kind(pd.Timestamp(r.date).date()))),
                             html.Td(F(r.actual_kwh)), html.Td(F(r.a_kwh)), html.Td(pct(r.a_err_pct)),
                             html.Td(F(r.b_kwh)), html.Td(pct(r.b_err_pct))]))
    foot = []
    if len(bt):
        mae = lambda col: "–" if bt[col].dropna().empty else f"{F(bt[col].abs().mean(), 1)} % ({bt[col].notna().sum()} {t(lang, 'fc_days_n')})"
        foot = [html.Tfoot(html.Tr([html.Td(t(lang, "fc_mean_abs")), html.Td(""), html.Td(""), html.Td(""), html.Td(mae("a_err_pct")),
                                    html.Td(""), html.Td(mae("b_err_pct"))]))]
    head = html.Tr([html.Th(t(lang, "col_date")), html.Th(t(lang, "fc_daytype")), html.Th(t(lang, "fc_actual") + " (kWh)"),
                    html.Th("A (kWh)"), html.Th(t(lang, "fc_err") + " A"), html.Th("B (kWh)"), html.Th(t(lang, "fc_err") + " B")])
    return [
        html.Div(className="grid2 eq", children=[
            card(f"{t(lang, 'fc_tomorrow')} · {dt_lbl(tomorrow)}", [graph(f_tom)], right=" · ".join(tot), why=t(lang, "fc_tom_why")),
            card(f"{t(lang, 'fc_today')} · {dt_lbl(today)}", [graph(f_tod)], why=t(lang, "fc_today_why"))]),
        card(t(lang, "fc_how"), [html.Ol([html.Li(t(lang, k)) for k in ("fc_s1", "fc_s2", "fc_s4")], className="why", style={"paddingLeft": "20px"}),
                                 html.P([html.B(t(lang, "fc_next") + " "), t(lang, "fc_s3")], className="why")]),
        card(t(lang, "fc_bt"), [html.Div(className="scroll", children=html.Table(
            className="t center", children=[html.Thead(head), html.Tbody(rows)] + foot))], why=t(lang, "fc_bt_why")),
        card(t(lang, "cal_title"), [
            grid_table(lang, ("cal_from", "cal_to", "cal_what", "cal_kind"),
                       [(f"{a:%d.%m.%Y}", f"{b:%d.%m.%Y}", t(lang, k), t(lang, "kind_" + x)) for a, b, x, k in cal.PERIODS]),
            html.P([t(lang, "cal_src") + " ", html.A("TH Köln, Semesterplan WiSe 2026/27", href=cal.SOURCE, target="_blank")], className="small")],
             why=t(lang, "cal_why")),
    ]


def page_forecast(ds: DataSource, lang: str):
    e = ds.energy_per_day()
    de = lang == "de"
    F = lambda v: fmt(v, 1, lang=lang)
    head = html.Tr([html.Th(t(lang, "col_date")), html.Th(t(lang, "col_wd"))] + [html.Th(m) for m in METERS] +
                   [html.Th(t(lang, "col_all")), html.Th(t(lang, "col_note"))])
    rows, full = [], []
    if len(e):
        kwh = e.pivot_table(index="day", columns="meter_id", values="kwh")
        mins = e.groupby("day")["minutes"].min()
        for d in kwh.index:
            dd = pd.Timestamp(d)
            weekend = dd.weekday() >= 5
            partial = mins.get(d, 0) < 1380
            vals = [kwh.loc[d].get(m) for m in METERS]
            if not weekend and not partial:
                full.append(vals)
            note = t(lang, "incomplete") if partial else (t(lang, "weekend") if weekend else "")
            rows.append(html.Tr([html.Td(f"{dd:%d.%m.%Y}"), html.Td(wd(dd, lang))] + [html.Td(F(v)) for v in vals] +
                                [html.Td(html.B(F(sum(x for x in vals if x is not None and pd.notna(x))))), html.Td(note, className="small")],
                                className="we" if weekend else None))
    foot = []
    if full:
        mean = [sum(v[i] for v in full if v[i] is not None and pd.notna(v[i])) / len(full) for i in range(len(METERS))]
        foot = [html.Tfoot(html.Tr([html.Td(t(lang, "mean_wd")), html.Td("")] + [html.Td(F(v)) for v in mean] +
                                   [html.Td(F(sum(mean))), html.Td(t(lang, "mean_note"), className="small")]))]
    return [html.Div(className="row", children=[html.Div([html.Nav("Campus › " + t(lang, "nav_forecast"), className="crumb"),
                                                          html.H1(t(lang, "fc_title")),
                                                          html.P(t(lang, "fc_goal"), className="intro")]),
                                                html.Span(t(lang, "fc_status"), className="status-chip")]),
            *forecast_cards(ds, lang),
            card(f"{t(lang, 'fc_days')} (kWh)", [html.Div(className="scroll", children=html.Table(
                className="t center", children=[html.Thead(head), html.Tbody(rows)] + foot))],
                 right=f"{len(rows)} {'Tage' if de else 'days'}", why=t(lang, "fc_table_why"))]


def page_admin(ds: DataSource, lang: str):
    out = [html.Div(className="row", children=[html.Div([html.Nav("Campus › " + t(lang, "nav_admin"), className="crumb"),
                                                         html.H1(t(lang, "ad_title"))])])]
    h = ds.health(14)
    if h is None:
        out.append(html.Div(t(lang, "en_missing"), className="empty"))
    elif h is PENDING:
        out.append(html.Div(tx(lang, "preparing"), className="empty"))
    else:
        f = h["files"][["file_day", "file_name", "size_mb", "collector_versions", "readings", "ts_min", "ts_max"]]
        out.append(card(t(lang, "files"), [table(f.astype(str))]))
        c = h["completeness"]
        if len(c):
            pv = c.pivot_table(index=["file_day", "meter_id"], columns="plan", values="complete_running").reset_index()
            for k in ("fast", "slow", "harmonics"):
                if k in pv:
                    pv[k] = (pv[k] * 100).round(1).astype(str) + " %"
            pv.columns = [str(x) for x in pv.columns]
            out.append(card(t(lang, "compl"), [table(pv.astype(str)), html.P(t(lang, "compl_note"), className="small")]))
        o = h["outages"]
        out.append(card(t(lang, "outages"), [table(o.astype(str)) if len(o) else html.Div(t(lang, "none"), className="empty")]))
    st = ds.status_events(25)
    st["time"] = st["t"].dt.strftime("%d %b %H:%M:%S")
    out.append(card(t(lang, "status_log"), [table(st[["time", "meter_id", "event", "detail"]])]))
    out.append(alarm_report_card(lang))
    out.append(audit_card(lang))
    return out


# =============================================================================================
# Stage 1 platform: phone status page, reports and files, downloads
FILE_KINDS = [  # (regex, group key, needs db_files right)
    (re.compile(r"^READ_ME_FIRST[\w.-]*\.pdf$"), "f_guides", False),
    (re.compile(r"^campus_day_\d{4}-\d{2}-\d{2}\.zip$"), "f_days", False),
    (re.compile(r"^campus_live_1min\.csv$"), "f_live", False),
    (re.compile(r"^common_\d{4}-\d{2}-\d{2}\.db$"), "f_full", True),
]


def file_kind(name: str):
    for rx, group, needs_db in FILE_KINDS:
        if rx.match(name):
            return group, needs_db
    return None, None


def may_download(role: str, name: str) -> bool:
    group, needs_db = file_kind(name)
    if group is None or not auth.allowed(role, "/files"):
        return False
    return not needs_db or auth.ROLES.get(role, auth.ROLES["guest"])["db_files"]


def report_table(ds: DataSource, week: dt.date | None = None) -> tuple[pd.DataFrame, dict | None]:
    wk = en_week(ds, ds.en50160(wait=120), week or "complete")     # a download may wait for the first calculation
    if not wk:
        return pd.DataFrame(), None
    rows = []
    for m in METERS:
        r = wk["rows"][m]
        for k in EN_KEEP:
            c = r["cells"].get(k)
            if c is None:
                continue
            rows.append({"week": wk["week"].isoformat(), "meter": m, "parameter": EN_LABELS[k], "value": c["text"],
                         "limit": wk["limits"].get(k, ""), "verdict": c["verdict"], "coverage_pct": round(r["coverage"] * 100)})
    return pd.DataFrame(rows), wk


REPORT_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>EN 50160 weekly report {week}</title>
<style>body{{font-family:Arial,sans-serif;color:#10232B;margin:32px;max-width:1000px}}h1{{font-size:22px}}
table{{border-collapse:collapse;width:100%;font-size:13px}}th,td{{border-bottom:1px solid #DCDFD6;padding:6px 8px;text-align:right}}
th:first-child,td:first-child{{text-align:left}}th{{color:#5C6B70;font-size:12px;text-transform:uppercase}}
.FAIL{{color:#9F1D20;font-weight:600}}.PASS{{color:#1F6B3A;font-weight:600}}.NO_DATA{{color:#5C6B70}}
.note{{font-size:12px;color:#3D4F57;line-height:1.5}}@media print{{body{{margin:12mm}}}}</style></head><body>
<h1>EN 50160 weekly assessment · week of {week}</h1>
<p class="note">Campus Power Monitor · TH Köln Campus Gummersbach · five Janitza UMG 800 meters · created {created}.<br>
Indicative only: meters on internal boards, 10-min values from 1-s readings (not IEC 61000-4-30 class A), one week instead
of a year for frequency. Flicker is not readable over Modbus. Each cell: worst-phase 95th percentile of the week; U 100 %:
lowest–highest 10-min mean. A verdict needs at least 90 % of the week's 10-min values, otherwise NO_DATA.
Print this page to PDF from the browser (Ctrl+P).</p>
<table><thead><tr><th>meter</th>{heads}<th>coverage</th></tr></thead><tbody>{rows}
<tr><td>limit</td>{limits}<td></td></tr></tbody></table></body></html>"""


EXPORT_RES = ("1min", "10min", "1h", "1s")
DAY_RX = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def export_frame(ds: DataSource, d0: dt.date, d1: dt.date, meters: list[str], res: str) -> pd.DataFrame:
    """Measured values of local days d0..d1 as one wide table: time (local and UTC), meter, one column per value."""
    s0 = ds.utc_naive(dt.datetime.combine(d0, dt.time(0), TZ))
    e0 = ds.utc_naive(dt.datetime.combine(d1 + dt.timedelta(days=1), dt.time(0), TZ))
    if res == "1s":
        df = ds.q("""SELECT ts_utc, signal, value FROM raw WHERE plan = 'fast' AND meter_id = ? AND ts_utc >= ? AND ts_utc < ?""",
                  [meters[0], s0, e0])
        wide = df.pivot_table(index="ts_utc", columns="signal", values="value", aggfunc="first").reset_index() if len(df) else df
        if len(wide):
            wide.insert(1, "meter_id", meters[0])
    elif res == "1h":
        wide = ds.q("""SELECT date_trunc('hour', ts_utc) AS ts_utc, meter_id, sum(avg) / 60000.0 AS energy_kwh FROM agg
                       WHERE rate = '1min' AND signal = 'p_total_w' AND meter_id IN (SELECT unnest(?)) AND ts_utc >= ? AND ts_utc < ?
                       GROUP BY 1, 2 ORDER BY 1, 2""", [meters, s0, e0])
    else:
        df = ds.q("""SELECT ts_utc, meter_id, signal, avg FROM agg
                     WHERE rate = ? AND meter_id IN (SELECT unnest(?)) AND ts_utc >= ? AND ts_utc < ?""", [res, meters, s0, e0])
        wide = df.pivot_table(index=["ts_utc", "meter_id"], columns="signal", values="avg").reset_index() if len(df) else df
    if not len(wide):
        return pd.DataFrame(columns=["ts_local", "ts_utc", "meter_id"])
    wide = wide.sort_values(["ts_utc", "meter_id"]).reset_index(drop=True)
    ts = pd.to_datetime(wide["ts_utc"])
    wide.insert(0, "ts_local", ts.dt.tz_localize("UTC").dt.tz_convert(TZ).dt.strftime("%Y-%m-%d %H:%M:%S"))
    wide["ts_utc"] = ts.dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    wide.columns.name = None
    return wide


def csv_text(df: pd.DataFrame, fmt_: str) -> str:
    """fmt 'de': semicolon and decimal comma with a BOM, so German Excel opens it by double-click."""
    if fmt_ == "de":
        return "\ufeff" + df.to_csv(sep=";", decimal=",", index=False, float_format="%.6g")
    return df.to_csv(index=False, float_format="%.6g")


def export_href(d0: str, d1: str, meters: list[str], res: str, fmt_: str) -> str:
    return f"/export.csv?from={d0}&to={d1}&meters={','.join(meters)}&res={res}&fmt={fmt_}"


def alarm_frame(lang: str, days: int | None = 30) -> pd.DataFrame:
    """Alarm report: one row per level change of a meter, newest first, in readable words."""
    df = eventlog.read("alarms", days)
    lvl = lambda x: t(lang, "lvl_" + x) if x else "–"
    def detail(r):
        out = []
        for code in filter(None, r["hard"].split(";")):
            k, *arg = code.split(":")
            out.append(t(lang, k).format(*arg))
        sigs = [SIG_LABEL.get(x, x) for x in filter(None, r["signals"].split(";"))]
        if sigs:
            out.append(", ".join(sigs))
        for code in filter(None, r["causes"].split(";")):
            k, *arg = code.split(":")
            out.append("→ " + t(lang, k).format(*arg))
        return " · ".join(out) or "–"
    acks = eventlog.read("acks", None)
    acks = acks[acks["action"].isin(["ack", "shelve"])].sort_values("t")
    by, rsn, resp = [], [], []
    for _, r in df.iterrows():
        a = None
        if r["to"] in ACTIVE and len(acks):
            later = df[(df["meter"] == r["meter"]) & (df["t"] > r["t"])]
            end = later["t"].min() if len(later) else pd.Timestamp.max
            c = acks[(acks["meter"] == r["meter"]) & (acks["t"] >= r["t"]) & (acks["t"] < end)]
            a = c.iloc[0] if len(c) else None
        if a is None:
            by.append("–" if r["to"] in ACTIVE else ""), rsn.append(""), resp.append("")
            continue
        by.append(f"{a['user']} · {a['t']:%d.%m. %H:%M}")
        rsn.append(t(lang, "rsn_" + a["reason"]) + (f": {a['note']}" if a["note"] else ""))
        resp.append(f"{(a['t'] - r['t']).total_seconds() / 60:.0f} min")
    return pd.DataFrame({t(lang, "col_time"): df["t"].dt.strftime("%d.%m.%Y %H:%M"), t(lang, "col_meter"): df["meter"],
                         t(lang, "col_from"): df["from"].map(lvl), t(lang, "col_to"): df["to"].map(lvl),
                         t(lang, "col_detail"): [detail(r) for _, r in df.iterrows()],
                         t(lang, "col_ackby"): by, t(lang, "col_reason"): rsn, t(lang, "col_resp"): resp})


def alert_feedback_card(lang: str):
    """Last 30 days per meter: how many alerts, how many acknowledged, how fast, how many false alarms (tuning input)."""
    a = eventlog.read("alarms", 30)
    k = eventlog.read("acks", 30)
    starts = a[a["to"].isin(ACTIVE) & ~a["from"].isin(ACTIVE)]
    rows = []
    for m in METERS:
        n = int((starts["meter"] == m).sum())
        km = k[(k["meter"] == m) & (k["action"] == "ack")]
        if not n and km.empty:
            continue
        resp = []
        for _, r in starts[starts["meter"] == m].iterrows():
            c = km[km["t"] >= r["t"]]
            if len(c):
                resp.append((c["t"].min() - r["t"]).total_seconds() / 60)
        fa = km[km["reason"] == "false_alarm"]
        sigs = pd.Series(";".join(fa["signals"]).split(";")).replace("", pd.NA).dropna().value_counts()
        rows.append(html.Tr([html.Td(m, className="mono"), html.Td(n), html.Td(len(km)),
                             html.Td(f"{pd.Series(resp).median():.0f} min" if resp else "–"), html.Td(len(fa)),
                             html.Td(", ".join(f"{SIG_LABEL.get(x, x)} ({c})" for x, c in sigs.head(3).items()) or "–")]))
    head = html.Tr([html.Th(t(lang, k_)) for k_ in ("col_meter", "fb_alerts", "fb_acked", "fb_resp", "fb_false", "fb_sigs")])
    body = (html.Div(className="scroll", children=html.Table(className="t", children=[html.Thead(head), html.Tbody(rows)]))
            if rows else html.Div(t(lang, "fb_none"), className="empty"))
    return card(t(lang, "fb_title"), [body], why=t(lang, "fb_why"))


def alarm_report_card(lang: str):
    df = alarm_frame(lang, 30)
    body = (html.Div(className="scroll", children=html.Table(className="t", children=[
                html.Thead(html.Tr([html.Th(c) for c in df.columns])),
                html.Tbody([html.Tr([html.Td(v) for v in r]) for r in df.itertuples(index=False)])]))
            if len(df) else html.Div(t(lang, "rep_alarm_none"), className="empty"))
    return card(t(lang, "rep_alarm_title"), [body], right=html.A("CSV", href="/report/alarms.csv", className="btn-s"),
                why=t(lang, "rep_alarm_why"))


def audit_card(lang: str):
    df = eventlog.read("audit", 30)
    ev = lambda e: t(lang, "ev_" + e) if t(lang, "ev_" + e) != "ev_" + e else e
    body = (html.Div(className="scroll", children=html.Table(className="t", children=[
                html.Thead(html.Tr([html.Th(t(lang, k)) for k in ("col_time", "col_user", "col_role", "col_event", "col_detail", "col_ip")])),
                html.Tbody([html.Tr([html.Td(f"{r.t:%d.%m.%Y %H:%M:%S}"), html.Td(r.user or "–"), html.Td(r.role or "–"),
                                     html.Td(ev(r.event)), html.Td(r.detail or "–", className="small"), html.Td(r.ip, className="mono")])
                            for r in df.itertuples(index=False)])]))
            if len(df) else html.Div(t(lang, "audit_none"), className="empty"))
    return card(t(lang, "audit_title"), [body], right=html.A("CSV", href="/report/audit.csv", className="btn-s"),
                why=t(lang, "audit_why"))


def install_files(server, ds: DataSource, files_dir: str | None):
    from flask import Response, abort, send_from_directory
    from markupsafe import escape

    @server.after_request
    def audit_downloads(resp):                         # audit log: every file, export and report handed out
        from flask import request
        if resp.status_code == 200 and request.path.startswith(("/download/", "/export.csv", "/report/")):
            me = auth.current()
            q = request.query_string.decode()[:200]
            eventlog.append("audit", user=me["user"], role=me["role"], event="download",
                            detail=request.path + ("?" + q if q else ""),
                            ip=request.headers.get("X-Forwarded-For", request.remote_addr or "?").split(",")[0].strip())
        return resp

    @server.route("/report/alarms.csv")
    def report_alarms():
        if not auth.allowed(auth.current()["role"], "/files"):
            abort(404)
        df = alarm_frame("en", None)
        return Response(csv_text(df, "std"), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="alarm_report.csv"'})

    @server.route("/report/audit.csv")
    def report_audit():
        if auth.current()["role"] != "admin":
            abort(404)
        df = eventlog.read("audit", None)
        df["t"] = df["t"].dt.strftime("%Y-%m-%d %H:%M:%S")
        return Response(csv_text(df, "std"), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="audit_log.csv"'})

    @server.route("/download/<path:name>")
    def download(name):
        if not files_dir or "/" in name or "\\" in name or not may_download(auth.current()["role"], name):
            abort(404)
        if not os.path.isfile(os.path.join(files_dir, name)):
            abort(404)
        return send_from_directory(files_dir, name, as_attachment=True, max_age=0)

    @server.route("/export.csv")
    def export_csv():
        from flask import request
        if not auth.allowed(auth.current()["role"], "/files"):
            abort(404)
        a = request.args
        d0s, d1s, res, fmt_ = a.get("from", ""), a.get("to", a.get("from", "")), a.get("res", "1min"), a.get("fmt", "de")
        meters = [m for m in a.get("meters", "").split(",") if m in METERS] or list(METERS)
        if not (DAY_RX.match(d0s) and DAY_RX.match(d1s)) or res not in EXPORT_RES or fmt_ not in ("de", "std"):
            abort(400)
        d0, d1 = dt.date.fromisoformat(d0s), dt.date.fromisoformat(d1s)
        days = (d1 - d0).days + 1
        if days < 1 or days > (2 if res == "1s" else 31) or (res == "1s" and len(meters) != 1):
            return Response("1-s values: one meter and at most 2 days. Other resolutions: at most 31 days.",
                            status=400, mimetype="text/plain")
        try:
            df = export_frame(ds, d0, d1, meters, res)
        except duckdb.IOException:
            return Response("The database is being updated. Please try again in a minute.", status=503, mimetype="text/plain")
        who = meters[0] if len(meters) == 1 else ("all" if len(meters) == len(METERS) else "-".join(meters))
        name = f"campus_{res}_{who}_{d0s}" + ("" if d0 == d1 else f"_to_{d1s}") + ".csv"
        return Response(csv_text(df, fmt_), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @server.route("/report/en50160.<fmt>")
    def report(fmt):
        if not auth.allowed(auth.current()["role"], "/files") or fmt not in ("csv", "html"):
            abort(404)
        from flask import request
        w = request.args.get("week", "")                # Monday of the week, e.g. 2026-12-07; empty = last complete week
        if w and not DAY_RX.match(w):
            abort(400)
        try:
            week = dt.date.fromisoformat(w) if w else None
        except ValueError:
            abort(400)
        df, wk = report_table(ds, week)
        if wk is None:
            if ds.pending("en50160"):
                return Response("The EN 50160 report is being calculated. Please try again in a few minutes.",
                                status=503, mimetype="text/plain")
            abort(404)
        name = f"EN50160_week_{wk['week']:%Y-%m-%d}"
        if fmt == "csv":
            return Response(df.to_csv(index=False), mimetype="text/csv",
                            headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})
        heads = "".join(f"<th>{escape(EN_LABELS[k])}</th>" for k in EN_KEEP)
        body = ""
        for m in METERS:
            r = wk["rows"][m]
            tds = "".join(f'<td>{escape(c["text"])}<br><span class="{c["verdict"]}">{c["verdict"]}</span></td>' if c else "<td>–</td>"
                          for c in (r["cells"].get(k) for k in EN_KEEP))
            body += f"<tr><td>{m}</td>{tds}<td>{r['coverage'] * 100:.0f} %</td></tr>"
        limits = "".join(f"<td>{escape(wk['limits'].get(k, ''))}</td>" for k in EN_KEEP)
        html_out = REPORT_HTML.format(week=f"{wk['week']:%d %b %Y}", created=dt.datetime.now(TZ).strftime("%d %b %Y %H:%M"),
                                      heads=heads, rows=body, limits=limits)
        return Response(html_out, mimetype="text/html")


def page_status(ds: DataSource, lang: str):
    """One column, big numbers: for phones (IT, electricians)."""
    seen = ds.last_seen()
    now = pd.Timestamp.now(tz=TZ)
    live = ds.live_last()
    age = (now - pd.Timestamp(live)).total_seconds() / 60 if live else None
    online = [m for m in METERS if m in seen.index and (now - seen.loc[m, "t"]).total_seconds() < 300]
    ok = len(online) == len(METERS) and age is not None and age < 5
    head = html.Div(className="status-head " + ("ok" if ok else "bad"), children=[
        html.B(t(lang, "st_ok") if ok else t(lang, "st_problem")),
        html.Span(f"{len(online)}/{len(METERS)} {t(lang, 'st_online')} · " +
                  (f"{t(lang, 'delay')}: {age:.1f} min" if age is not None else t(lang, "no_live")))])
    return [html.Div(className="row", children=[html.Div([html.Nav("Campus › " + t(lang, "nav_status"), className="crumb"),
                                                          html.H1(t(lang, "st_title"))])]),
            head, card(t(lang, "st_card"), [html.Div(id="alert-panel", className="alert-list", children=alert_panel(ds, lang, live=True)),
                                            html.P(t(lang, "sa_why").format(days=al.HISTORY_DAYS, k=int(al.K), mins=al.MIN_MINUTES), className="small"),
                                            html.P(t(lang, "st_note"), className="small")], why=t(lang, "st_card_why")),
            alert_feedback_card(lang)]


def files_days_table(ds: DataSource, lang: str, files_dir: str | None, role: str, fmt_: str):
    """One row per day, newest first, with download buttons."""
    e = ds.energy_per_day()
    de = lang == "de"
    head = html.Tr([html.Th(t(lang, "col_date")), html.Th(t(lang, "col_wd")), html.Th(t(lang, "f_col_e")),
                    html.Th(t(lang, "f_col_1m")), html.Th(t(lang, "f_col_1s")), html.Th(t(lang, "f_full")), html.Th(t(lang, "col_note"))])
    rows = []
    if len(e):
        tot = e.groupby("day").agg(kwh=("kwh", "sum"), minutes=("minutes", "min")).sort_index(ascending=False)
        for d, r in tot.head(31).iterrows():
            ds_ = f"{pd.Timestamp(d):%Y-%m-%d}"
            dd = pd.Timestamp(d)
            dbname = f"common_{ds_}.db"
            full = (html.A("SQLite", href=f"/download/{dbname}", className="btn-s")
                    if files_dir and os.path.isfile(os.path.join(files_dir, dbname)) and may_download(role, dbname) else "–")
            rows.append(html.Tr([
                html.Td(f"{dd:%d.%m.%Y}"), html.Td(wd(dd, lang)),
                html.Td(fmt(r["kwh"], 1, lang=lang)),
                html.Td(html.A("CSV", href=export_href(ds_, ds_, list(METERS), "1min", fmt_), className="btn-s")),
                html.Td(html.Div(className="btn-row", children=[html.A(m, href=export_href(ds_, ds_, [m], "1s", fmt_), className="btn-s")
                                                                for m in METERS])),
                html.Td(full),
                html.Td(t(lang, "incomplete") if r["minutes"] < 1380 else "", className="small")]))
    return html.Div(className="scroll", children=html.Table(className="t center", children=[html.Thead(head), html.Tbody(rows)]))


def en_reports_card(ds: DataSource, lang: str):
    """EN 50160 report of every recorded week, newest first."""
    en = ds.en50160()
    weeks = en_weeks(en)
    if not weeks:
        return card(t(lang, "f_reports"), [html.Div(tx(lang, "preparing") if en is PENDING else t(lang, "f_en_none"), className="empty")])
    s, today, rows = en["summary"], dt.datetime.now(TZ).date(), []
    wk = pd.to_datetime(s["week_start"]).dt.date
    for w in weeks:
        cov = s.loc[(wk == w) & s["param"].isin(EN_KEEP), "min_coverage"].min()
        end = w + dt.timedelta(days=6)
        note = "f_wk_run" if end >= today else ("f_wk_low" if pd.notna(cov) and cov < 0.9 else "f_wk_ok")
        rows.append(html.Tr([html.Td(f"{w:%d.%m.}–{end:%d.%m.%Y}"), html.Td(f"{w.isocalendar().week}"),
                             html.Td(fmt(cov * 100, 0, lang=lang) + " %" if pd.notna(cov) else "–"), html.Td(t(lang, note)),
                             html.Td(html.Div(className="btn-row", children=[
                                 html.A("HTML / PDF", href=f"/report/en50160.html?week={w}", target="_blank", className="btn-s"),
                                 html.A("CSV", href=f"/report/en50160.csv?week={w}", className="btn-s")]))]))
    head = html.Tr([html.Th(t(lang, k)) for k in ("f_wk", "f_wk_no", "f_wk_cov", "col_note", "f_wk_dl")])
    return card(t(lang, "f_en_title"), [html.Div(className="scroll", style={"maxHeight": "330px"}, children=html.Table(
        className="t", children=[html.Thead(head), html.Tbody(rows)]))], why=t(lang, "f_en_why"))


def page_files(ds: DataSource, lang: str, files_dir: str | None, me: dict):
    out = [html.Div(className="row", children=[html.Div([html.Nav("Campus › " + t(lang, "nav_files"), className="crumb"),
                                                         html.H1(t(lang, "f_title")),
                                                         html.P(t(lang, "f_intro"), className="intro")])])]
    fmt_pick = dcc.RadioItems(id="files-fmt", options=[{"label": t(lang, "f_fmt_de"), "value": "de"},
                                                       {"label": t(lang, "f_fmt_std"), "value": "std"}],
                              value="de", persistence=True, persistence_type="local", inline=True,
                              inputStyle={"marginRight": "6px"}, labelStyle={"marginRight": "18px"})
    out.append(card(t(lang, "f_days_title"), [
        html.Div(className="btn-row", style={"justifyContent": "flex-start", "alignItems": "center"},
                 children=[html.B(t(lang, "f_fmt")), fmt_pick]),
        html.Div(id="files-days", children=files_days_table(ds, lang, files_dir, me["role"], "de"))], why=t(lang, "f_days_why")))
    today = dt.datetime.now(TZ).date()
    opts_m = [{"label": t(lang, "f_all"), "value": "all"}] + [{"label": m, "value": m} for m in METERS]
    res_opts = [{"label": l, "value": v} for v, l in (("1min", "1-min means" if lang != "de" else "1-min-Mittel"),
                                                      ("10min", "10-min means" if lang != "de" else "10-min-Mittel"),
                                                      ("1h", "1-hour energy (kWh)" if lang != "de" else "1-Stunden-Energie (kWh)"),
                                                      ("1s", "1-s values" if lang != "de" else "1-s-Werte"))]
    out.extend([
        card(t(lang, "f_custom"), [html.Div(className="controls", style={"boxShadow": "none", "border": 0, "padding": 0}, children=[
            html.Label([t(lang, "f_from"), dcc.DatePickerSingle(id="ex-from", date=str(today - dt.timedelta(days=7)), display_format="DD.MM.YYYY")]),
            html.Label([t(lang, "f_to"), dcc.DatePickerSingle(id="ex-to", date=str(today - dt.timedelta(days=1)), display_format="DD.MM.YYYY")]),
            html.Label([t(lang, "f_meters"), dcc.Dropdown(opts_m, "all", id="ex-meters", clearable=False, style={"minWidth": "160px"})]),
            html.Label([t(lang, "f_res"), dcc.Dropdown(res_opts, "1min", id="ex-res", clearable=False, style={"minWidth": "200px"})]),
            html.A(t(lang, "f_dl"), id="ex-link", href="#", className="btn-accent")])], why=t(lang, "f_custom_why")),
        en_reports_card(ds, lang),
    ])
    out.append(alarm_report_card(lang))
    if files_dir and os.path.isdir(files_dir):            # the files of the synced folder, as before
        groups: dict[str, list] = {}
        for name in sorted(os.listdir(files_dir), reverse=True):
            g, _ = file_kind(name)
            if g and may_download(me["role"], name):
                groups.setdefault(g, []).append(name)
        for g in ("f_guides", "f_days", "f_live", "f_full"):
            names = groups.get(g, [])
            if names:
                items = [html.Li([html.A(n, href=f"/download/{n}"),
                                  html.Span(f"  {os.path.getsize(os.path.join(files_dir, n)) / 1e6:,.1f} MB", className="small")])
                         for n in names[:60]]
                out.append(card(t(lang, g), [html.Ul(items, className="files")],
                                right=t(lang, "f_full_note") if g == "f_full" else None))
    return out


def open_users(path: str | None, host: str):
    """Users file -> auth.Users. Refuses to serve other devices without a login."""
    import sys
    if path and os.path.exists(os.path.expanduser(path)):
        u = auth.Users(path)
        if not u.data["users"]:
            sys.exit(f"{path} has no users yet: python dashboard/users.py add <name> --role admin")
        return u
    if path:
        sys.exit(f"Users file not found: {path}\nCreate the first account: python dashboard/users.py add <name> --role admin")
    if host not in ("127.0.0.1", "localhost"):
        sys.exit("Serving other devices (--host " + host + ") needs a login: add --users dashboard/users.json")
    return None


# =============================================================================================
def nightly(ds: DataSource, every_s: int = 1800):
    """Look every 30 min for a day that is complete and not analysed yet. In practice it finds one shortly after 01:00."""
    while True:
        try:
            ds.nilm_update()
        except Exception as exc:                         # never stop the dashboard because of this
            print(f"nilm nightly: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        time.sleep(every_s)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Campus Power Monitor dashboard")
    ap.add_argument("--db", required=True, help="its.duckdb written by the analysis package")
    ap.add_argument("--analysis", help="folder of the analysis package (for health report and EN 50160)")
    ap.add_argument("--live", help="campus_live.db from collector v1.1.0+ (usually in the synced sciebo folder)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8050)
    ap.add_argument("--users", help="users file (dashboard/users.py); with it, everyone must sign in")
    ap.add_argument("--files", help="folder offered on the Reports & files page (usually the synced sciebo folder)")
    ap.add_argument("--debug", action="store_true")
    a = ap.parse_args(argv)
    users = open_users(a.users, a.host)
    ds = DataSource(a.db, a.analysis, a.live)
    app = build_app(ds, users=users, files_dir=a.files)
    threading.Thread(target=nightly, args=(ds,), name="nilm-nightly", daemon=True).start()
    print(f"Dashboard: http://{a.host}:{a.port}  (Ctrl+C to stop)")
    app.run(host=a.host, port=a.port, debug=a.debug)


if __name__ == "__main__":
    main()
