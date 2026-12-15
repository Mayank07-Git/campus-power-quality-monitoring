# Floor plan page (`/plan`)

Energy view of building A, drawn in the dashboard's own style (schematic, not to scale; no network
topology). Each meter is a dot in its sub-distribution room (amber), with a tag outside the building:
power now, or "no data" / "not released". Rooms a meter supplies are tinted in its colour.

## Files

| File | What | Change it when |
|---|---|---|
| `dashboard/floors.json` | the drawing: rooms per row, corridors, stairs, atria (traced once from the fire brigade plan, 08/2021) | a room is missing or a new floor is added |
| `dashboard/locations.json` | the meters: room, floor, `supplies` (rooms behind each meter) | the electricians confirm the supplied rooms |
| `dashboard/floorplan.py` | small functions that read both files and draw one floor | rarely |

No plan pictures are used, so nothing from the internal fire brigade plan is shipped.

## Filling in the supplied rooms

When Thomas Richter or Carsten Röttger confirm which rooms each meter supplies:

1. Add the room numbers to the meter's `"supplies"` in `locations.json`, e.g. `["3.101", "3.102", "3.103"]`.
2. Run `python -m pytest -q tests/test_floorplan.py`, then restart the dashboard.

Only the file changes, not the code.
