# Floor plan page (`/plan`)

Shows where each meter is, from the energy side (no network topology): one dot per meter in its
sub-distribution room. Dot size = power now, green = data arriving, red = no data for 5 minutes,
grey = not released (UMG 2.215).

## Files

| File | In git | What |
|---|---|---|
| `dashboard/locations.json` | yes | meter → room, floor, plan, position (x, y from 0 to 1), supplied rooms, highlighted area |
| `dashboard/floorplan.py` | yes | small functions: read and check the file, draw one floor |
| plan pictures (`A_2OG_teil1.jpg`, `A_3OG_teil1.jpg`) | **no** | crops of the fire brigade plan, building A, 08/2021 |

The pictures stay out of git: they are internal fire brigade plans. Put them in `~/its_plans`
(or pass `--plans-dir`). Without them the page still works and draws a plain outline.

## Filling in the supplied rooms

When the electricians (Thomas Richter, Carsten Röttger) confirm which rooms each meter supplies:

1. Add the room numbers to `"supplies"`, e.g. `["2.201", "2.202", "2.203"]`.
2. Optional: add `"area"`, a list of corner points `[[x, y], ...]` (0 to 1, from the left and from the top of
   the picture). The page then highlights that area in the meter's colour.
3. Run `python -m pytest -q tests/test_floorplan.py` and restart the dashboard.

Only this file changes, not the code.
