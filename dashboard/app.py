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

import duckdb
import pandas as pd
import plotly.graph_objects as go
from dash import Dash, Input, Output, State, ctx, dcc, html, no_update

import auth
import floorplan
from data import HARMONIC_LIMITS, JANITZA, METERS, PENDING, TZ, DataSource, pick_week
from i18n import t

# Pages rebuilt only on navigation, not by the 60-s timer: they hold dropdowns (a rebuild resets them)
# or slow tables. A page still waiting for a slow result keeps refreshing until it is there.
NO_TICK = ("/meter", "/plan", "/pq", "/admin", "/forecast", "/files")
SLOW_KEY = {"/pq": "en50160", "/admin": ("health", 14)}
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
FONT = "https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600;700&family=JetBrains+Mono:wght@400;600&display=swap"

SIGNAL_GROUPS = {
    "p": ("P per phase (W)", "P je Phase (W)", ["p_l1_w", "p_l2_w", "p_l3_w"]),
    "ptot": ("P total (W)", "P gesamt (W)", ["p_total_w"]),
    "q": ("Q per phase (var)", "Q je Phase (var)", ["q_l1_var", "q_l2_var", "q_l3_var"]),
    "u": ("Voltage L-N (V)", "Spannung L-N (V)", ["u_l1n_v", "u_l2n_v", "u_l3n_v"]),
    "i": ("Current (A)", "Strom (A)", ["i_l1_a", "i_l2_a", "i_l3_a", "i_n_a"]),
    "thdu": ("THD-U (%)", "THD-U (%)", ["thd_u_l1_pct", "thd_u_l2_pct", "thd_u_l3_pct"]),
    "thdi": ("THD-I (%)", "THD-I (%)", ["thd_i_l1_pct", "thd_i_l2_pct", "thd_i_l3_pct"]),
    "pf": ("cos φ (PF1)", "cos φ (PF1)", ["cosphi_l1", "cosphi_l2", "cosphi_l3"]),
    "f": ("Frequency (Hz)", "Frequenz (Hz)", ["f_hz"]),
}
RANGES = {"15m": (0.25, "1s"), "1h": (1, "1s"), "6h": (6, "1s"), "24h": (24, "1min"), "7d": (24 * 7, "1min"), "all": (24 * 120, "10min")}


def phase_of(signal: str) -> str:
    for p in ("l1", "l2", "l3"):
        if f"_{p}" in signal:
            return p
    return "n" if "_n_" in signal else "total"


def fig_base(height=260):
    f = go.Figure()
    f.update_layout(height=height, margin=dict(l=48, r=12, t=8, b=36), paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="rgba(0,0,0,0)", font=dict(family="IBM Plex Sans, Arial", size=12, color=INK2),
                    legend=dict(orientation="h", y=1.02, x=0, yanchor="bottom", font=dict(size=12)),
                    hovermode="x unified", colorway=["#10232B", "#A85A00", "#4C7A8A", "#F0B429", "#8A968F"])
    f.update_xaxes(gridcolor=LINE, linecolor="#B9C2BB", zeroline=False)
    f.update_yaxes(gridcolor=LINE, linecolor="#B9C2BB", zeroline=False)
    return f


def graph(fig):
    return dcc.Graph(figure=fig, config={"displaylogo": False, "responsive": True}, style={"width": "100%"})


def kpi(label, value, unit, note):
    return html.Div(className="kpi", children=[html.Span(label, className="lbl"),
                                               html.Span([value, html.Small(unit)], className="val"),
                                               html.Span(note, className="note")])


def power_kpi(lang, kw):
    return kpi(t(lang, "k_power"), fmt(kw, 1), "kW", tx(lang, "p_now_note"))


def live_chip(lang, ts):
    """'Live: X min behind the meters'; assets/live_age.js recounts it every 5 s with the viewer's own clock."""
    ts = pd.Timestamp(ts)
    if ts.tzinfo is None:
        ts = ts.tz_localize(TZ)
    age = (pd.Timestamp.now(tz=TZ) - ts).total_seconds()
    return html.Span(f"{t(lang, 'live')}: {age / 60:.1f} min {t(lang, 'behind')}", className="chip ok live-age",
                     **{"data-ts": str(int(ts.timestamp() * 1000)), "data-label": t(lang, "live"),
                        "data-behind": t(lang, "behind")})


def card(title, children, right=None, cls="card"):
    head = [html.H2(title)] + ([html.Span(right, className="small")] if right else [])
    return html.Section(className=cls, children=[html.Div(head, className="card-head")] + list(children))


def fmt(v, nd=0, dash="–"):
    if v is None or pd.isna(v):
        return dash
    return f"{v:,.{nd}f}".replace(",", " ")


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

    app.layout = html.Div([
        dcc.Location(id="url"),
        dcc.Store(id="lang", storage_type="local", data="en"),
        dcc.Interval(id="tick", interval=60_000),
        dcc.Interval(id="fast", interval=LIVE_REFRESH_MS),
        html.Header(className="top", children=html.Div(className="top-in", children=[
            html.Div(className="brand", children=[
                html.Img(src=app.get_asset_url("bolt.svg"), width=26, height=26, alt=""),
                html.Div([html.B(id="brand"), html.Small(id="campus")])]),
            html.Nav(id="nav", className="nav"),
            html.Div(className="top-right", children=[
                html.Span(id="data-until", className="pill pill-accent"),
                html.Span(id="who", className="who"),
                html.Button("EN", id="btn-en", className="lang-btn", n_clicks=0),
                html.Button("DE", id="btn-de", className="lang-btn", n_clicks=0)]),
        ])),
        html.Main(id="page", className="main"),
        html.Div(className="foot", children="Read-only · data: common collector → sciebo → DuckDB · ITS Case Study 1, TH Köln"),
    ])

    @app.callback(Output("lang", "data"), Input("btn-en", "n_clicks"), Input("btn-de", "n_clicks"),
                  State("lang", "data"), prevent_initial_call=True)
    def set_lang(_a, _b, cur):
        return {"btn-en": "en", "btn-de": "de"}.get(ctx.triggered_id, cur)

    @app.callback(Output("nav", "children"), Output("brand", "children"), Output("campus", "children"),
                  Output("btn-en", "className"), Output("btn-de", "className"), Output("who", "children"),
                  Input("url", "pathname"), Input("lang", "data"), Input("tick", "n_intervals"))
    def header(path, lang, _n):
        me = auth.current()
        nav = [dcc.Link(t(lang, k), href=p, className="active" if (path or "/") == p else "")
               for p, k in pages if auth.allowed(me["role"], p)]
        who = [] if me["user"] == "local" else [html.Span(f"{me['name']} · {me['role']}"), " ",
                                                 html.A(tx(lang, "password"), href="/password"), " ",
                                                 html.A(t(lang, "logout"), href="/logout")]
        on = lambda x: "lang-btn on" if lang == x else "lang-btn"
        return nav, t(lang, "brand"), t(lang, "campus"), on("en"), on("de"), who

    @app.callback(Output("data-until", "children"), Input("lang", "data"), Input("fast", "n_intervals"))
    def data_until(lang, _n):                         # every 10 s: only the live file's time (cheap), DuckDB if no live file
        try:
            live = ds.live_last()
            if live:
                return f"● {t(lang, 'live')} · {live:%H:%M:%S}"
            last = ds.last_time()
            return f"{t(lang, 'data_until')} {last:%a %d %b · %H:%M}" if last else t(lang, "no_data")
        except duckdb.IOException:
            return no_update

    @app.callback(Output("ov-pnow", "children"), Output("ov-live", "children"),
                  Input("ov-fast", "n_intervals"), State("lang", "data"), prevent_initial_call=True)
    def overview_live(_n, lang):                      # Overview only: newest total power and delay, from the live file
        lp = ds.live_power_kw()
        if lp is None:
            return no_update, no_update
        return power_kpi(lang, lp["kw"]), live_chip(lang, lp["ts"])

    last_pages = {}                                   # (path, lang) -> last good page, shown while the DB is busy

    @app.callback(Output("page", "children"), Input("url", "pathname"), Input("lang", "data"), Input("tick", "n_intervals"))
    def route(path, lang, _n):
        me = auth.current()
        path = path or "/"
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
            last_pages[(path, lang)] = page
            return page
        except duckdb.IOException:
            return last_pages.get((path, lang)) or html.Div(t(lang, "db_busy"), className="empty")

    @app.callback(Output("md-body", "children"), Input("md-meter", "value"), Input("md-range", "value"),
                  Input("md-signal", "value"), State("lang", "data"))
    def meter_body(meter, rng, group, lang):
        return meter_detail_body(ds, lang, meter or "R3105", rng or "1h", group or "p")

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
            card(t(lang, "plan_floor"), [
                html.Label([t(lang, "plan_floor"), dcc.Dropdown([{"label": p["title"], "value": k} for k, p in fl["floors"].items()],
                                                                first, id="plan-floor", clearable=False, style={"minWidth": "320px"})]),
                dcc.Graph(id="plan-fig", figure=plan_fig(ds, first),
                          config={"displaylogo": False, "responsive": True, "scrollZoom": True})]),
            card(t(lang, "plan_list"), [table(pd.DataFrame(rows))]),
            html.P(t(lang, "plan_note"), className="small")]


# =============================================================================================
def page_overview(ds: DataSource, lang: str):
    last = ds.last_time()
    day = last.date()
    lm = ds.latest_minute()
    seen = ds.last_seen()
    names = ds.meter_names()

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
    chips.append(html.Span(id="ov-live", style={"display": "contents"},
                           children=live_chip(lang, live) if live else html.Span(t(lang, "no_live"), className="chip warn")))
    kpis = html.Section(className="kpis", children=[
        html.Div(id="ov-pnow", style={"display": "contents"},
                 children=power_kpi(lang, p_now) if lp is not None else kpi(t(lang, "k_power"), fmt(p_now, 1), "kW", t(lang, "k_power_note"))),
        kpi(t(lang, "k_energy"), fmt(e_today, 0), "kWh", t(lang, "k_energy_note")),
        kpi(t(lang, "k_peak"), fmt(peak_v, 1), "kW", peak_t),
        kpi(t(lang, "k_base"), fmt(base, 1), "kW", t(lang, "k_base_note")),
        kpi(t(lang, "k_compl"), fmt(compl.mean() * 100 if len(compl) else None, 1), "%", t(lang, "k_compl_note")),
        kpi(t(lang, "k_pq"), f"{fmt(u['min'].min(), 0)}–{fmt(u['max'].max(), 0)}" if len(u) else "–", "V", t(lang, "k_pq_note")),
    ])

    # power chart: minutes since midnight on a common axis
    f = fig_base(280)
    f.add_vrect(x0=8, x1=18, fillcolor=ACCENT, opacity=0.12, line_width=0,
                annotation_text=t(lang, "lecture"), annotation_position="bottom left",
                annotation_font=dict(size=11, color=INK3))
    if len(cmp):
        x = cmp.index.hour + cmp.index.minute / 60
        f.add_scatter(x=x, y=cmp.values, name=f"{cmp_lbl} ({cmp_day:%a %d %b})", line=dict(color="#6F7B75", width=2, dash="dash"))
    if len(today):
        x = today.index.hour + today.index.minute / 60
        f.add_scatter(x=x, y=today.values, name=f"{t(lang, 'today')} ({day:%a %d %b})", line=dict(color=INK, width=2.5))
    f.update_xaxes(range=[0, 24], tickvals=[0, 3, 6, 9, 12, 15, 18, 21, 24],
                   ticktext=[f"{h:02d}:00" for h in (0, 3, 6, 9, 12, 15, 18, 21, 24)])
    f.update_yaxes(title_text="kW", rangemode="tozero")
    chart = card(f"{t(lang, 'chart_today')} {cmp_lbl}", [graph(f)], cls="card span2")

    # side: attention + data health
    problems = []
    for m in METERS:
        if m not in seen.index:
            problems.append(f"{m}: {t(lang, 'none')}")
        elif (last - seen.loc[m, "t"]).total_seconds() >= 900:
            problems.append(f"{m}: {t(lang, 'stale')} {seen.loc[m, 't']:%d %b %H:%M}")
    health_rows = []
    for m in METERS:
        v = compl.get(m)
        pct = 0 if v is None or pd.isna(v) else v * 100
        health_rows.append(html.Div(className="health-row", children=[
            html.Span(m, className="mono"), html.Div(className="bar", children=html.Span(style={"width": f"{pct:.1f}%",
                                                     "background": INK if pct >= 99 else (ACCENT if pct >= 95 else "#9F1D20")})),
            html.Span(f"{pct:.1f} %", style={"textAlign": "right"})]))
    side = html.Section(className="card side", children=[
        html.Div(className="card-head", children=[html.H2(t(lang, "attention"))]),
        html.Div(t(lang, "no_alerts"), className="empty") if not problems else
        html.Div([html.Div(p, className="chip bad") for p in problems], className="chips"),
        html.H2(t(lang, "data_health")), *health_rows,
        html.H2(t(lang, "maint")), html.Div(t(lang, "maint_empty"), className="empty"),
    ])

    # meter cards with 24 h sparkline
    spark = ds.series_1min(["p_total_w"], METERS, last - dt.timedelta(hours=24), last + dt.timedelta(minutes=1))
    cards = []
    for m in METERS:
        row = lm.loc[m] if m in lm.index else pd.Series(dtype=float)
        g = lambda s: row.get(s) if s in row.index else None
        sp = spark[spark.meter_id == m]
        fs = go.Figure(go.Scatter(x=sp["t"], y=sp["avg"] / 1000, line=dict(color=INK, width=1.5), hoverinfo="skip"))
        fs.update_layout(height=60, margin=dict(l=0, r=0, t=0, b=0), paper_bgcolor="rgba(0,0,0,0)",
                         plot_bgcolor="rgba(0,0,0,0)", xaxis=dict(visible=False), yaxis=dict(visible=False), showlegend=False)
        seen_t = seen.loc[m, "t"] if m in seen.index else None
        cards.append(html.Article(className="meter", children=[
            html.Div([html.Span(m, className="id"), html.Span(f"  {JANITZA[m]} · {names.get(m, '')}", className="sub")]),
            html.Span([fmt((g("p_total_w") or 0) / 1000, 2), html.Small(" kW", className="small")], className="big"),
            dcc.Graph(figure=fs, config={"staticPlot": True}, style={"height": "60px"}),
            html.Div(className="kv", children=[
                "P L1 / L2 / L3", html.B(f"{fmt(g('p_l1_w'))} / {fmt(g('p_l2_w'))} / {fmt(g('p_l3_w'))} W"),
                "U L1-N", html.B(f"{fmt(g('u_l1n_v'), 1)} V"),
                "cos φ L1", html.B(fmt(g("cosphi_l1"), 3)),
                "THD-I L1", html.B(f"{fmt(g('thd_i_l1_pct'), 1)} %"),
                t(lang, "last_seen"), html.B(f"{seen_t:%H:%M:%S}" if seen_t is not None else "–"),
            ]),
        ]))
    meters = card(t(lang, "meters_now"), [html.Div(cards, className="meters")], right=t(lang, "mean_60s") if live else None, cls="card span2")

    return [html.Div(className="row", children=[html.Div([html.Nav(t(lang, "ov_crumb"), className="crumb"),
                                                          html.H1(t(lang, "ov_title"))]),
                                                html.Div(chips, className="chips")]),
            kpis, html.Div(className="grid", children=[chart, side, meters]),
            dcc.Interval(id="ov-fast", interval=LIVE_REFRESH_MS)]


# =============================================================================================
def page_meter(ds: DataSource, lang: str):
    names = ds.meter_names()
    opts = [{"label": f"{m} · {JANITZA[m]} · {names.get(m, '')}", "value": m} for m in METERS]
    rng = [{"label": l, "value": v} for v, l in [("15m", "15 min (1 s, live)"), ("1h", "1 h (1 s)"), ("6h", "6 h (1 s)"), ("24h", "24 h (1 min)"),
                                                  ("7d", "7 d (1 min)"), ("all", "all (10 min)")]]
    sig = [{"label": (de if lang == "de" else en), "value": k} for k, (en, de, _) in SIGNAL_GROUPS.items()]
    return [html.Div(className="row", children=[html.Div([html.Nav("Campus › " + t(lang, "nav_meter"), className="crumb"),
                                                          html.H1(t(lang, "md_title"))])]),
            html.Div(className="controls", children=[
                html.Label([t(lang, "meter"), dcc.Dropdown(opts, "R3105", id="md-meter", clearable=False, style={"minWidth": "280px"})]),
                html.Label([t(lang, "range"), dcc.Dropdown(rng, "1h", id="md-range", clearable=False)]),
                html.Label([t(lang, "signal"), dcc.Dropdown(sig, "p", id="md-signal", clearable=False, style={"minWidth": "220px"})]),
            ]),
            dcc.Loading(html.Div(id="md-body"), color=INK)]


def meter_detail_body(ds: DataSource, lang: str, meter: str, rng: str, group: str):
    last = ds.last_time()
    hours, res = RANGES[rng]
    start = last - dt.timedelta(hours=hours)
    end = last + dt.timedelta(minutes=1)
    en_lbl, de_lbl, signals = SIGNAL_GROUPS[group]

    # phase table
    lm = ds.latest_minute()
    row = lm.loc[meter] if meter in lm.index else pd.Series(dtype=float)
    def v(s, nd):
        return fmt(row.get(s), nd) if s in row.index else "–"
    rows = [("U L-N (V)", "u_{p}n_v", 1), ("I (A)", "i_{p}_a", 2), ("P (W)", "p_{p}_w", 0), ("Q1 (var)", "q_{p}_var", 0),
            ("S (VA)", "s_{p}_va", 0), ("cos φ (PF1)", "cosphi_{p}", 3), ("THD-U (%)", "thd_u_{p}_pct", 2), ("THD-I (%)", "thd_i_{p}_pct", 1)]
    trs = [html.Tr([html.Th(""), html.Th("L1"), html.Th("L2"), html.Th("L3"), html.Th("N / total")])]
    totals = {"I (A)": v("i_n_a", 2), "P (W)": v("p_total_w", 0), "Q1 (var)": v("q_total_var", 0), "S (VA)": v("s_total_va", 0)}
    for lbl, pat, nd in rows:
        trs.append(html.Tr([html.Td(lbl)] + [html.Td(v(pat.format(p=p), nd), className="num") for p in ("l1", "l2", "l3")]
                           + [html.Td(totals.get(lbl, ""), className="num")]))
    trs.append(html.Tr([html.Td("f (Hz)"), html.Td(v("f_hz", 3), className="num"), html.Td(""), html.Td(""), html.Td("")]))
    phase_card = card(t(lang, "phase_table"), [html.Div(className="scroll", children=html.Table(className="t", children=trs))])

    # time series
    f = fig_base(320)
    if res == "1s":
        df = ds.series_1s(signals, meter, start, end)
        for s, g in df.groupby("signal"):
            f.add_scatter(x=g["t"], y=g["value"], name=s, mode="lines", line=dict(color=PHASE_COLORS[phase_of(s)], width=1.2))
        note = t(lang, "res_note_1s")
    else:
        df = (ds.series_1min if res == "1min" else ds.series_10min)(signals, [meter], start, end)
        for s, g in df.groupby("signal"):
            c = PHASE_COLORS[phase_of(s)]
            f.add_scatter(x=g["t"], y=g["max"], mode="lines", line=dict(width=0), showlegend=False, hoverinfo="skip")
            f.add_scatter(x=g["t"], y=g["min"], mode="lines", line=dict(width=0), fill="tonexty",
                          fillcolor="rgba(16,35,43,0.08)", showlegend=False, hoverinfo="skip")
            f.add_scatter(x=g["t"], y=g["avg"], name=s, mode="lines", line=dict(color=c, width=1.5))
        note = t(lang, "res_note_1m") if res == "1min" else "10 min"
    ts_card = card(f"{t(lang, 'ts_chart')}: {de_lbl if lang == 'de' else en_lbl}", [graph(f)], right=note, cls="card span2")

    # harmonics
    h = ds.harmonics_latest(meter)
    hu, hi = fig_base(260), fig_base(260)
    when = ""
    if len(h):
        when = f"{h['t'].iloc[0]:%d %b %H:%M}"
        u = h[h.kind == "u"]
        for p in ("l1", "l2", "l3"):
            up = u[u.phase == p].set_index("order")["avg"]
            if 1 in up.index and up[1]:
                pct = (up / up[1] * 100).drop(1, errors="ignore")
                pct = pct[pct.index <= 25]
                hu.add_bar(x=pct.index, y=pct.values, name=p.upper(), marker_color=PHASE_COLORS[p])
        hu.add_scatter(x=list(HARMONIC_LIMITS), y=list(HARMONIC_LIMITS.values()), mode="markers", name=t(lang, "limit"),
                       marker=dict(symbol="line-ew-open", size=18, color="#9F1D20", line=dict(width=2)))
        hu.update_layout(barmode="group", hovermode="x")
        hu.update_yaxes(title_text="%", type="log")
        hu.update_xaxes(dtick=1, title_text="order")
        i = h[(h.kind == "i") & (h.order > 1)]
        for p in ("l1", "l2", "l3", "n"):
            ip = i[i.phase == p].sort_values("order")
            if len(ip):
                hi.add_bar(x=ip["order"], y=ip["avg"], name=p.upper(), marker_color=PHASE_COLORS[p])
        hi.update_layout(barmode="group", hovermode="x")
        hi.update_xaxes(dtick=2, tick0=1, title_text="order")
        hi.update_yaxes(title_text="A")
    harm_u = card(t(lang, "harm_u"), [graph(hu)], right=when)
    harm_i = card(t(lang, "harm_i"), [graph(hi)], right=when)

    # this week vs last week (10 min, total P)
    wk = ds.series_10min(["p_total_w"], [meter], last - dt.timedelta(days=14), end)
    fw = fig_base(260)
    if len(wk):
        cut = last - dt.timedelta(days=7)
        for lbl, part, style in ((t(lang, "prev_week"), wk[wk.t < cut], dict(color="#6F7B75", dash="dash")),
                                 (t(lang, "this_week"), wk[wk.t >= cut], dict(color=INK))):
            if len(part):
                x = part["t"] + (dt.timedelta(days=7) if lbl == t(lang, "prev_week") else dt.timedelta(0))
                fw.add_scatter(x=x, y=part["avg"] / 1000, name=lbl, mode="lines", line=dict(width=1.8, **style))
        fw.update_yaxes(title_text="kW", rangemode="tozero")
    week_card = card(t(lang, "week_cmp"), [graph(fw)], cls="card span2")

    harm_u.className = "card span2"
    return html.Div(className="grid2", children=[ts_card, phase_card, harm_i, week_card, harm_u])


# =============================================================================================
EN_KEEP = ["voltage_95", "voltage_100", "frequency_995", "unbalance", "thd_u_meter", "thd_u_h2_40", "harmonic_h05", "harmonic_h15"]
EN_LABELS = {"voltage_95": "U 95 % (V)", "voltage_100": "U 100 % (V)", "frequency_995": "f (Hz)",
             "unbalance": "Unbal. (%)", "thd_u_meter": "THD-U (%)", "thd_u_h2_40": "THD-U h2–40 (%)",
             "harmonic_h05": "h5 (%)", "harmonic_h15": "h15 (%)"}


def en_week(ds: DataSource, en: dict | None = None, which: str = "complete") -> dict | None:
    """One week of the EN 50160 summary, ready for the table and the report: by default the last complete week
    (data.pick_week), with which="current" the running week.

    Every cell shows the worst-phase 95th percentile, except U 100 %: there the lowest and highest 10-min mean
    of the week count (limits 195.5–253 V), so that cell shows min–max from the 10-min values."""
    en = en or ds.en50160()
    if not en or en is PENDING or not len(en["summary"]):
        return None
    s = en["summary"]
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


def en_card(wk: dict, lang: str, label: str, report: bool):
    """EN 50160 table of one week (see en_week)."""
    keep = EN_KEEP
    head = html.Tr([html.Th("meter")] + [html.Th(EN_LABELS[k]) for k in keep] + [html.Th("coverage")])
    body = []
    for m in METERS:
        r = wk["rows"][m]
        cells = [html.Td(m, className="mono")]
        for k in keep:
            c = r["cells"].get(k)
            if c is None:
                cells.append(html.Td("–")); continue
            cells.append(html.Td([html.Span(c["text"], style={"fontWeight": 600, "color": "#9F1D20" if c["over"] else "#10232B"}),
                                  html.Br(), html.Span(c["verdict"], className=f"verdict v-{c['verdict']}")], className="num"))
        cells.append(html.Td(f"{r['coverage'] * 100:.0f} %", className="num"))
        body.append(html.Tr(cells))
    limrow = html.Tr([html.Td(t(lang, "limit"), className="small")] +
                     [html.Td(wk["limits"].get(k, ""), className="num small") for k in keep] + [html.Td("")])
    end = wk["week"] + dt.timedelta(days=6)
    parts = [html.Div(className="scroll", children=html.Table(className="t", children=[html.Thead(head), html.Tbody(body + [limrow])])),
             html.P(t(lang, "en_cell"), className="small")]
    if report:
        parts.append(html.P([t(lang, "en_report"), " ", html.A("HTML", href="/report/en50160.html"), " · ",
                             html.A("CSV", href="/report/en50160.csv")], className="small"))
    return card(f"{t(lang, 'en_table')} · {wk['week']:%d %b}–{end:%d %b %Y} ({label})", parts)


def page_pq(ds: DataSource, lang: str):
    out = [html.Div(className="row", children=[html.Div([html.Nav("Campus › " + t(lang, "nav_pq"), className="crumb"),
                                                         html.H1(t(lang, "pq_title"))])]),
           html.P(t(lang, "pq_note"), className="muted")]
    en = ds.en50160()
    if en is None:
        out.append(html.Div(t(lang, "en_missing"), className="empty"))
    elif en is PENDING:
        out.append(html.Div(tx(lang, "preparing"), className="empty"))
    else:
        wk = en_week(ds, en)                        # last complete week: the one with verdicts
        if wk:
            out.append(en_card(wk, lang, tx(lang, "wk_complete"), report=True))
        run = en_week(ds, en, which="current")       # running week below it, clearly marked as preliminary
        if run and (not wk or run["week"] != wk["week"]):
            out.append(en_card(run, lang, tx(lang, "wk_running"), report=False))
        ev = en["events"]
        out.append(card(t(lang, "events"), [table(ev) if len(ev) else html.Div(t(lang, "no_events"), className="empty")]))

    e = ds.energy_per_day()
    fe = fig_base(280)
    for m in METERS:
        g = e[e.meter_id == m]
        fe.add_bar(x=g["day"].astype(str), y=g["kwh"], name=m)
    fe.update_layout(barmode="stack", hovermode="x")
    fe.update_yaxes(title_text="kWh")
    note = "partial days: " + ", ".join(sorted({str(d) for d, n in zip(e["day"], e["minutes"]) if n < 1380})) if len(e) else ""

    tot = ds.series_10min(["p_total_w"], METERS, ds.last_time() - dt.timedelta(days=28), ds.last_time() + dt.timedelta(minutes=1))
    fh = fig_base(300)
    if len(tot):
        w = tot.pivot_table(index="t", columns="meter_id", values="avg").sum(axis=1, min_count=4) / 1000
        hm = pd.DataFrame({"day": w.index.strftime("%a %d %b"), "d": w.index.date, "hour": w.index.hour, "kw": w.values})
        p = hm.groupby(["d", "day", "hour"])["kw"].mean().reset_index().pivot(index="day", columns="hour", values="kw")
        order = hm.drop_duplicates("d").sort_values("d")["day"]
        p = p.reindex(order)
        fh.add_heatmap(z=p.values, x=list(p.columns), y=list(p.index), colorscale=[[0, "#F4F5F0"], [0.5, ACCENT], [1, INK]],
                       colorbar=dict(title="kW"), hovertemplate="%{y} %{x}:00 · %{z:.1f} kW<extra></extra>")
        fh.update_xaxes(dtick=2, title_text="hour")
        fh.update_layout(hovermode="closest")
    out.append(html.Div(className="grid2", children=[card(t(lang, "energy_days"), [graph(fe)], right=note),
                                                     card(t(lang, "heatmap"), [graph(fh)])]))
    return out


def page_nilm(ds: DataSource, lang: str):
    last = ds.last_time()
    df = ds.series_1s(["p_l1_w", "p_l2_w", "p_l3_w", "q_l1_var"], "R3105", last - dt.timedelta(hours=2), last + dt.timedelta(minutes=1))
    f = fig_base(340)
    for s, g in df.groupby("signal"):
        f.add_scatter(x=g["t"], y=g["value"], name=s, mode="lines",
                      line=dict(color=PHASE_COLORS[phase_of(s)], width=1.2, dash="dot" if s.startswith("q") else None))
    f.update_yaxes(title_text="W / var")
    return [html.Div(className="row", children=[html.Div([html.Nav("Campus › " + t(lang, "nav_nilm"), className="crumb"),
                                                          html.H1(t(lang, "nilm_title"))])]),
            html.P(t(lang, "nilm_text"), className="muted"),
            card("R3105 · 1 s · last 2 h", [graph(f)])]


def page_forecast(ds: DataSource, lang: str):
    e = ds.energy_per_day()
    tab = e.pivot_table(index="day", columns="meter_id", values="kwh").round(1).reset_index()
    tab["day"] = tab["day"].astype(str)
    return [html.Div(className="row", children=[html.Div([html.Nav("Campus › " + t(lang, "nav_forecast"), className="crumb"),
                                                          html.H1(t(lang, "fc_title"))])]),
            html.P(t(lang, "fc_text"), className="muted"),
            card(f"{t(lang, 'fc_days')} (kWh)", [table(tab, num_cols=tuple(METERS))], right=f"{len(tab)} days")]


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


def report_table(ds: DataSource) -> tuple[pd.DataFrame, dict | None]:
    wk = en_week(ds, ds.en50160(wait=120))          # a download may wait for the first calculation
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


def install_files(server, ds: DataSource, files_dir: str | None):
    from flask import Response, abort, send_from_directory
    from markupsafe import escape

    @server.route("/download/<path:name>")
    def download(name):
        if not files_dir or "/" in name or "\\" in name or not may_download(auth.current()["role"], name):
            abort(404)
        if not os.path.isfile(os.path.join(files_dir, name)):
            abort(404)
        return send_from_directory(files_dir, name, as_attachment=True, max_age=0)

    @server.route("/report/en50160.<fmt>")
    def report(fmt):
        if not auth.allowed(auth.current()["role"], "/files") or fmt not in ("csv", "html"):
            abort(404)
        df, wk = report_table(ds)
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
    lm = ds.latest_minute()
    seen = ds.last_seen()
    now = pd.Timestamp.now(tz=TZ)
    live = ds.live_last()
    age = (now - pd.Timestamp(live)).total_seconds() / 60 if live else None
    online = [m for m in METERS if m in seen.index and (now - seen.loc[m, "t"]).total_seconds() < 300]
    ok = len(online) == len(METERS) and age is not None and age < 5
    head = html.Div(className="status-head " + ("ok" if ok else "bad"), children=[
        html.B(t(lang, "st_ok") if ok else t(lang, "st_problem")),
        html.Span(f"{len(online)}/{len(METERS)} {t(lang, 'st_online')} · " +
                  (f"{t(lang, 'live')} {age:.1f} min" if age is not None else t(lang, "no_live")))])
    names = ds.meter_names()
    rows = []
    for m in METERS:
        r = lm.loc[m] if m in lm.index else pd.Series(dtype=float)
        on = m in online
        last = seen.loc[m, "t"].strftime("%d %b %H:%M:%S") if m in seen.index else "–"
        rows.append(html.Div(className="status-row" + ("" if on else " off"), children=[
            html.Div([html.B(m), html.Small(" " + names.get(m, ""))]),
            html.Div(className="status-vals", children=[
                html.Span([fmt(r.get("p_total_w", float("nan")) / 1000, 1), html.Small(" kW")]),
                html.Span([fmt(r.get("u_l1n_v"), 1), html.Small(" V")]),
                html.Span([fmt(r.get("f_hz"), 2), html.Small(" Hz")])]),
            html.Small(f"{t(lang, 'st_last')}: {last}" + ("" if on else f" · {t(lang, 'st_offline')}"))]))
    return [html.Div(className="row", children=[html.Div([html.Nav("Campus › " + t(lang, "nav_status"), className="crumb"),
                                                          html.H1(t(lang, "st_title"))])]),
            head, html.Div(rows, className="status-list"), html.P(t(lang, "st_note"), className="small")]


def page_files(ds: DataSource, lang: str, files_dir: str | None, me: dict):
    out = [html.Div(className="row", children=[html.Div([html.Nav("Campus › " + t(lang, "nav_files"), className="crumb"),
                                                         html.H1(t(lang, "f_title"))])]),
           html.P(t(lang, "f_intro"), className="muted")]
    rep = [html.Li([html.B(t(lang, "f_en")), " ", html.A("HTML / PDF", href="/report/en50160.html", target="_blank"), " · ",
                    html.A("CSV", href="/report/en50160.csv")])]
    out.append(card(t(lang, "f_reports"), [html.Ul(rep, className="files")]))
    if not files_dir or not os.path.isdir(files_dir):
        out.append(html.Div(t(lang, "f_nofolder"), className="empty"))
        return out
    groups: dict[str, list] = {}
    for name in sorted(os.listdir(files_dir), reverse=True):
        g, _ = file_kind(name)
        if g and may_download(me["role"], name):
            groups.setdefault(g, []).append(name)
    for g in ("f_guides", "f_days", "f_live", "f_full"):
        names = groups.get(g, [])
        if not names:
            continue
        items = []
        for n in names[:60]:
            size = os.path.getsize(os.path.join(files_dir, n)) / 1e6
            items.append(html.Li([html.A(n, href=f"/download/{n}"), html.Span(f"  {size:,.1f} MB", className="small")]))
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
    app = build_app(DataSource(a.db, a.analysis, a.live), users=users, files_dir=a.files)
    print(f"Dashboard: http://{a.host}:{a.port}  (Ctrl+C to stop)")
    app.run(host=a.host, port=a.port, debug=a.debug)


if __name__ == "__main__":
    main()
