"""Floor plan page: where each meter is and what it supplies (energy view, no network topology).

Everything about places lives in locations.json. The plan pictures stay outside git (they are
fire brigade plans): put them in the folder given by --plans-dir (default ~/its_plans).
When a picture is missing, a plain outline is drawn instead, so the page always works.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import plotly.graph_objects as go

HERE = Path(__file__).resolve().parent
LOCATIONS = HERE / "locations.json"
PLAN_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
PLAN_FILE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}\.(jpg|jpeg|png)$")


def load_locations(path: str | os.PathLike = LOCATIONS) -> dict:
    """Read locations.json and check the parts the page relies on."""
    with open(path, encoding="utf-8") as f:
        loc = json.load(f)
    for key, plan in loc["plans"].items():
        if not PLAN_KEY_RE.match(key) or not PLAN_FILE_RE.match(plan["file"]):
            raise ValueError(f"bad plan entry: {key}")
    for m in loc["meters"]:
        if m["plan"] not in loc["plans"]:
            raise ValueError(f"meter {m['id']}: unknown plan {m['plan']}")
        if not (0 <= m["x"] <= 1 and 0 <= m["y"] <= 1):
            raise ValueError(f"meter {m['id']}: x and y must be between 0 and 1")
    return loc


def plans_dir(given: str | None = None) -> Path:
    return Path(os.path.expanduser(given or os.environ.get("ITS_PLANS") or "~/its_plans"))


def plan_image_path(loc: dict, key: str, folder: Path) -> Path | None:
    """The picture file of one plan, or None if the key is unknown or the file is missing."""
    plan = loc["plans"].get(key)
    if plan is None:
        return None
    p = folder / plan["file"]
    return p if p.is_file() else None


def meters_on(loc: dict, key: str) -> list[dict]:
    return [m for m in loc["meters"] if m["plan"] == key]


def marker_color(m: dict, online: set[str]) -> str:
    if not m.get("released", True):
        return "#8A968F"          # not released: grey, no data
    return "#1D7A55" if m["id"] in online else "#B42318"


def marker_size(kw: float | None) -> float:
    """Marker grows with power so the energy picture shows at a glance."""
    if kw is None or kw != kw:
        return 14
    return 14 + min(abs(kw), 60) * 0.6


def hover_text(m: dict, kw: float | None, online: set[str]) -> str:
    lines = [f"<b>{m['id']}</b> · room {m['room']}", m.get("place", "")]
    if not m.get("released", True):
        lines.append("not released for reading")
    elif m["id"] in online:
        lines.append(f"P now: {kw:.1f} kW" if kw == kw and kw is not None else "P now: –")
    else:
        lines.append("no data for more than 5 min")
    sup = m.get("supplies") or []
    lines.append("supplies: " + (", ".join(sup) if sup else "to be confirmed by the electricians"))
    return "<br>".join(x for x in lines if x)


def area_trace(m: dict, color: str) -> go.Scatter | None:
    """Highlighted rooms behind a meter: a closed polygon in plan coordinates (0..1, y from the top)."""
    pts = m.get("area") or []
    if len(pts) < 3:
        return None
    xs = [p[0] for p in pts] + [pts[0][0]]
    ys = [1 - p[1] for p in pts] + [1 - pts[0][1]]
    return go.Scatter(x=xs, y=ys, mode="lines", fill="toself", line=dict(color=color, width=1),
                      fillcolor=_rgba(color, 0.18),
                      hoverinfo="skip", showlegend=False)


def _rgba(hex_color: str, alpha: float) -> str:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return f"rgba({r},{g},{b},{alpha})"


def plan_figure(loc: dict, key: str, kw_now: dict, online: set[str], image_url: str | None) -> go.Figure:
    """One floor: picture (or outline), highlighted supply areas, one marker per meter."""
    plan = loc["plans"][key]
    aspect = plan.get("aspect", 0.7)                   # height / width of the picture
    f = go.Figure()
    if image_url:
        f.add_layout_image(dict(source=image_url, xref="x", yref="y", x=0, y=1, sizex=1, sizey=1,
                                sizing="stretch", layer="below", opacity=0.9))
    else:
        f.add_shape(type="rect", x0=0.02, y0=0.02, x1=0.98, y1=0.98, line=dict(color="#B9C2BB", dash="dot"))
        f.add_annotation(x=0.5, y=0.5, text="plan picture not installed (schematic)", showarrow=False,
                         font=dict(color="#8A968F"))
    ms = meters_on(loc, key)
    for m in ms:
        tr = area_trace(m, marker_color(m, online))
        if tr is not None:
            f.add_trace(tr)
    f.add_trace(go.Scatter(
        x=[m["x"] for m in ms], y=[1 - m["y"] for m in ms], mode="markers+text",
        text=[m["id"] for m in ms], textposition="top center", textfont=dict(size=12, color="#10232B"),
        marker=dict(size=[marker_size(kw_now.get(m["id"])) for m in ms],
                    color=[marker_color(m, online) for m in ms], line=dict(color="white", width=2), opacity=0.9),
        hovertext=[hover_text(m, kw_now.get(m["id"]), online) for m in ms], hoverinfo="text", showlegend=False))
    f.update_xaxes(range=[0, 1], visible=False, fixedrange=False)
    f.update_yaxes(range=[0, 1], visible=False, scaleanchor="x", scaleratio=aspect, fixedrange=False)
    f.update_layout(height=560, margin=dict(l=0, r=0, t=0, b=0), paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="rgba(0,0,0,0)", dragmode="pan", hoverlabel=dict(align="left"))
    return f
