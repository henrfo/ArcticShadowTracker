# Archive

What the site keeps for good. Everything here is written by the scheduled jobs; nothing is edited by hand.
Norwegian military and police ships are in it from 31 December 2026.

## `<year>/<date>.json`: one file per UTC day

Written three days after the day ends, then not changed, except for the radar checks marked `was`. `v` is the version of the format (now 1).

- `counts.ais`: ships heard, by category; `ship_hours_heard` (hours in which a ship was heard, summed over ships);
  silences that began that day, over 1 h and over 6 h. A silence with no known end counts as over 6 h.
  `not_fetched`: ships whose track could not be read.
- `counts.radar_checks`: position checks by result.
- `counts.sea_scan`: radar passes over the five sea areas and the ship-sized objects in them. Each object is in `../detections/`.
- `ships`, by MMSI: `name`, `imo`, `flag` (from the MMSI), `watch` (why the ship is watched), `received` (positions that day), and
  - `positions`: the first position received in each hour, `[time, lat, lon, speed in knots, course, received by]`
  - `gaps`: every silence of more than 60 minutes that began that day, `[from, [lat, lon], received by, to, [lat, lon], received by, minutes]`.
    The last four are `null` when the ship was not heard again within two days.
- `radar_checks`: is there a ship on radar where the AIS says? `confirmed`, `not_found`, `unclear` (something is there, but too
  small or too near the image edge to tell), `no_coverage` (outside the image) or `failed` (image not read; tried again later). `km` is the distance from the AIS position. A check that came late for an
  earlier day is in the next file written; its own `time` is right.
  `was`: the first result, where the check was measured again on 2026-12-29 under rules version 2.

A silence is not in itself AIS switched off. Far from land only satellites receive AIS, a few times a day.
`received by`: `terra` and `offshore` are Norwegian stations, `satellite` is satellites.

Everything received is kept here, also positions that cannot be the ship's: many Chinese fishing vessels are heard once or twice
by satellite at places hundreds of km apart. They count in `counts.ais`. The site leaves them out: `src/confirmed.py`.

Before 2026-12-16 `ships` is `null`: the AIS was no longer available when the archive began. The radar checks from those days
are those recovered from earlier versions of the site's files.

## `ships.json`: every watched ship

By MMSI: first and last date on AIS here, flag, and each `name`, `imo`, `ship_type`, `length_m` and `watch` it has had, as
`[value, first date, last date]`. A ship that changes flag gets a new MMSI; its IMO number links the two.

## `2026-before-archive.json.gz`: 2026 before the archive began

Fetched once, on 2026-12-29, from Kystdatahuset for the ships on the watch lists that day; not every ship is in it. By MMSI:
`[time (UTC), lat, lon]`, about one position an hour, 1 January to 15 December. From land stations only, so nothing far from the
Norwegian coast, and no data for November.

## Sources

AIS: BarentsWatch / Norwegian Coastal Administration, NLOD; positions are thinned to one an hour and rounded to four decimals.
Radar: contains modified Copernicus Sentinel data. Category `sanctioned`: OpenSanctions, CC BY-NC 4.0, so non-commercial use.
