"""Floor plan page: locations file, figure, page and picture route."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "dashboard"))

import app as dash_app  # noqa: E402
import auth  # noqa: E402
import floorplan  # noqa: E402
from data import METERS  # noqa: E402
from test_dashboard_platform import PW, env, login, page  # noqa: E402,F401


def test_locations_file_is_valid_and_covers_all_meters():
    loc = floorplan.load_locations()
    ids = {m["id"] for m in loc["meters"]}
    assert set(METERS) <= ids                                   # every recorded meter has a place
    assert all(m["released"] is False for m in loc["meters"] if m["id"] not in METERS)


def test_bad_locations_are_refused(tmp_path):
    loc = floorplan.load_locations()
    loc["meters"][0]["x"] = 1.5
    p = tmp_path / "loc.json"
    p.write_text(json.dumps(loc))
    with pytest.raises(ValueError):
        floorplan.load_locations(p)
    loc = floorplan.load_locations()
    loc["plans"]["A_2OG_1"]["file"] = "../secret.ini"
    p.write_text(json.dumps(loc))
    with pytest.raises(ValueError):
        floorplan.load_locations(p)


def test_figure_with_and_without_picture():
    loc = floorplan.load_locations()
    f = floorplan.plan_figure(loc, "A_2OG_1", {"R2115": 12.0}, {"R2115"}, None)
    assert "schematic" in f.layout.annotations[0].text               # no picture: outline, still works
    f = floorplan.plan_figure(loc, "A_2OG_1", {"R2115": 12.0}, {"R2115"}, "/plan-image/A_2OG_1")
    assert f.layout.images[0].source == "/plan-image/A_2OG_1"
    hover = " ".join(f.data[-1].hovertext)
    assert "12.0 kW" in hover and "not released" in hover          # R2215 shown grey, never with values


def test_plan_page_and_picture_route(env, tmp_path):
    app, ds, _tmp = env
    e = app.server.test_client()
    login(e, "gast")
    txt = page(e, "/plan")
    assert "R3105" in txt and "3.105" in txt and "to be confirmed" in txt
    assert e.get("/plan-image/A_2OG_1").status_code == 404           # no picture installed
    assert e.get("/plan-image/users").status_code == 404                # only keys from locations.json
    leak = e.get("/plan-image/..%2Fusers.json")                           # not this route: Dash page, no file
    assert b"scrypt" not in leak.data and b"secret" not in leak.data
    pics = tmp_path / "plans"
    pics.mkdir()
    (pics / "A_2OG_teil1.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * 20)
    app2 = dash_app.build_app(ds, users=auth.Users(tmp_path / "users.json"), plans_dir=str(pics))
    c = app2.server.test_client()
    assert c.get("/plan-image/A_2OG_1").status_code in (302, 401)    # not signed in: no picture
    login(c, "gast")
    assert c.get("/plan-image/A_2OG_1").status_code == 200
