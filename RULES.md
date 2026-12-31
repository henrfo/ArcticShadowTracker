# Rules

The rules in full, and what has changed in them. The site itself: https://arcticshadowtracker.eu. Distances in nautical miles (nm), times in UTC.

Ships broadcast where they are over AIS. The Sentinel-1 satellites take radar images that show ships at night and
through cloud. This site compares the two, and publishes where they disagree.

## What is published

**Findings**: radar contradicts AIS.

- No ship at a ship's AIS position in two radar images in a row (three for ships not on a sanctions list). An image counts
  only when the whole area within 0.8 nm is in it, nothing there stands out from the sea, and radar finds at least two in
  three of the nearest other ships on AIS in the same image.
- A ship that is not on AIS, keeping close to one that is, in two radar images or more.

A finding ends when radar shows the ship at its AIS position again, or when there are no new images. Each finding has
its own page with every image.

A finding that turns out wrong is set aside, not deleted, and stays in the list on the map. A ship that stops sending AIS where it
should be heard is a reason to look at the next radar image, not an entry. If radar sees a ship there without AIS, it is published as a finding.

**Ships not on AIS**, on the map for 7 days: in six sea areas, every radar pass is compared with the ships on AIS
at that minute. An echo outside 12 nm that no ship on AIS explains is looked at again at 10 m. It is shown when it is
bright in both radar channels, as a hull is, and at most 400 m long. Radar does not show whose ship it is, and warships
need not carry AIS. About five days later each is compared with [Global Fishing Watch](https://globalfishingwatch.org), which looks for ships in the same images and has AIS from more satellites; a ship they have AIS for is removed. Of
the first 17, they had also seen all 17, and had AIS for 4. In the area east of 31.8°E, where Norwegian receivers hear less, a ship
is shown only after they have answered: they had AIS for 9 of the first 11 there.

**Replay**: up to 30 days, from 16 December 2026 when the archive of AIS begins. Older than 7 days it shows one position
an hour, and Norwegian military and police ships are in it from 31 December 2026. Ships whose AIS positions are impossible are left out.

**Ship pages**: one per ship that radar did not find at its AIS position, unless it has a finding, with the pictures.

**[Kola in and out](https://arcticshadowtracker.eu/kola/)**: every cargo ship and tanker that sails past a line along the Norwegian-Russian border at sea, up to
74.5°N. The line lies 1.5° of longitude (25 to 30 nm) west of the border, because the open Norwegian AIS stops at the border itself. A
ship counts when it is heard at least 1° west of the line and then at least 0.5° east of it, or the other way, so drifting over the line does not
count. Norwegian territorial waters are west of it, so ships to the Varanger fjord do not count. North of 73°N ships are heard less often,
and some that pass there are missed. Until 30 December 2026 the line was 31°E; the whole list was counted again. Ships of 50 m
or more, or of unknown length; ships that state no type from 100 m. Each radar image over the ship's AIS position from three days
before to three days after is checked in the same way as for a finding. On the map: ships radar did not find at their AIS position,
in an image where it found at least two in three of the other ships checked; and ships on radar that are not on AIS, here or at Global
Fishing Watch. In the list also: positions no ship could sail between. Not being heard is not marked. When a ship crossed the line between two
positions more than 12 hours apart, the list says "by" and gives the later one. One image
without the ship is enough for the map, but not for a finding. The ring stays on the map, however old, and the picture is on the
ship's row in the list. Norwegian military and police ships are not cargo ships, and not in the list. From 11
January 2027 the list is compared with Global Fishing Watch's for 30 December to 5 January; the aim, set before that week, is that at
least 95% of their passages are in it. The result is published whatever it is.

From 1 January 2024 to 15 December 2026 the passages come from the Norwegian Coastal Administration's open archive, by the same rule
(scripts/kola_before.py). It has few ships heard by satellite and nothing from November 2026, so passages are missing, and they are not in the
account below. A ship is one row by its IMO number, whatever name, flag or radio number it sent; the flag is the country of the radio number.

In and out are added up like an account, and the balance is in minus out since 16 December 2026. Every passage counts, however
short the stay, so a ship that goes in twice counts twice. Until 30 December 2026 ships that were out again within 24 hours were
left out of the numbers. **Inside**, past the border, there is no open Norwegian AIS. Their tracks there come from Global
Fishing Watch, about four days late: the hours each ship was heard, to about 10 km, or at the port while it was in one. A typical ship is
heard about one hour in five, so there are gaps, and a ship that is inside stays on the map where it was last heard. The sea scan also covers the Russian coast from Murmansk to the White Sea. A mark there is a ship that satellite radar saw, more than 5 km
from land, when Global Fishing Watch heard no ship on AIS within about 9 km in the same hour. It is not called a ship without AIS, because ships that do use AIS
are often not heard on this coast for a day or more.

## Which ships

Ships on the sanctions lists of the US, EU, UK, Switzerland, Canada and the UN, or on Ukraine's War & Sanctions list, which is
published but is not a sanction. They are matched by the IMO number the ship itself sends, and each page names the lists and links to the record.
Russian and Chinese ships, and Norwegian military and police ships for context. Tankers under these flags are followed too, and are shown as
tankers with their flag, nothing more: Benin, Cameroon, Comoros, Cook Islands, Djibouti, Eswatini, Gabon, Gambia, Guinea, Guyana, Ivory Coast, Malawi, Mongolia, Mozambique, Oman, Palau, Saint Kitts and Nevis, Sao Tome and Principe, Sierra Leone, Tanzania, Togo. Cargo ships and tankers of 100 m or more are checked against radar whatever their flag. Other
ships on AIS are shown as faint dots.

## How a finding is checked

- **Other ships in the same image.** For every image without the ship: did radar find the nearest other ships?
- **Sea state.** Wave height and wind at the spot and hour; radar sees ships less well in rough sea.
- **Who hears the ship.** Norwegian land stations hear ships out to about 40 to 70 nm. If they stop hearing a ship
  while they hear others where it claims to be, its signal does not come from there. When they hear it again, the
  silence stays on the record with its start and end.
- **Its track.** Real GPS positions jitter by a few metres. A track that does not is computed.
- **Other findings.** When radar sees one finding's ship within 30 km of where another finding's ship was last at
  a true position, within 14 days, both say so, with who heard that ship's signal at the time and the length radar
  measured beside the other ship's length on AIS.
- **The original image.** Each picture names its Sentinel-1 scene and links to it in Copernicus Browser.

## Limits

- Sentinel-1 does not image every place every day, and misses small ships.
- Ships without AIS are searched for in six areas, not in all Norwegian waters. Along the Russian coast ships are only marked as seen.
- Radar does not show whose ship an echo is.
- Satellites deliver messages with a ship's number and a position that is not the ship's. Nearly all of the false ones so
  far are the long-range AIS message, and nearly all are from Chinese ships, most of them fishing vessels. A ship heard only by
  satellite is shown when three of its positions fit together, within six hours and at 30 knots or less, and at least one comes
  from a normal message. In the archive of 16 to 26 December 2026 this leaves out 52 of 64 Chinese ships, 4 of 23 Russian ships and
  none of 46 sanctioned ones. [Global Fishing Watch](https://globalfishingwatch.org) had 46 of the Chinese ones elsewhere in the
  world on those days, none north of 41°N.
- GPS interference is measured by aircraft, so there is none to show where no aircraft fly.

## Sources

| Source | Used for | Licence |
|---|---|---|
| BarentsWatch AIS | Positions and tracks (Norwegian Coastal Administration) | NLOD |
| Kystdatahuset | AIS for whole areas, the look back over 2026, and ships' lengths and IMO numbers | NLOD |
| Danish Maritime Authority | AIS cross-check south of 60°N | As published |
| Copernicus Sentinel-1 | Radar images | Copernicus licence |
| OpenSanctions | Sanctions and shadow-fleet lists | CC BY-NC 4.0 |
| Global Fishing Watch | Earlier names, flags and owners of finding ships; second source for ships not on AIS and for the Kola list | Non-commercial |
| Open-Meteo | Waves and wind | CC BY 4.0 |
| gpsjam.org | GPS interference reported by aircraft | Credit gpsjam.org |
| NRK, The Barents Observer, High North News, gCaptain | Links to articles that name a ship | Links only |
| Map layers | Cables (© [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), ODbL), pipelines (EMODnet), zones (Kartverket), airports (OurAirports) | As published |

## Data

[ships.csv](https://arcticshadowtracker.eu/ships.csv) · [ships.geojson](https://arcticshadowtracker.eu/ships.geojson) · [cases.csv](https://arcticshadowtracker.eu/cases.csv) ·
[cases.geojson](https://arcticshadowtracker.eu/cases.geojson) · [kola.csv](https://arcticshadowtracker.eu/kola/kola.csv) · [feed.xml](https://arcticshadowtracker.eu/feed.xml) ·
[radar pictures](https://github.com/henrfo/ArcticShadowTracker/tree/radar-images). Non-commercial use (the
sanctions fields). Contains modified Copernicus Sentinel data from 2026 on.

**[Archive](https://github.com/henrfo/ArcticShadowTracker/tree/main/data/archive)**: one file per day, kept
for good, written three days after the day ends. It holds the hourly AIS position and every silence of more than an hour
of each sanctioned, shadow-fleet, Russian and Chinese ship, every radar check whatever its result, and how much was
checked. A separate file lists each name and IMO number those ships have used, with dates. Norwegian military and police
ships are in it from 31 December 2026.

## Rule versions

Every entry names the version of the rules that opened it, and links to the code as it was then.

| Version | From | What changed |
|---|---|---|
| 6 | 2026-12-30 | Going slowly near a cable or pipeline is no longer an entry, and an AIS gap is one only when radar has seen a ship there without AIS. Neither shows anything by itself. Earlier entries for slow ships are set aside. |
| 5 | 2026-12-29 | AIS: a ship heard only by satellite, whose positions do not fit together, is left out of the map, the replay, the ship pages and the identity errors. |
| 4 | 2026-12-29 | Radar: a slow ship is checked also when its nearest AIS position is up to 20 minutes from the image, if it cannot have moved more than about 0.4 nm since. Before, 5 minutes was the limit. |
| 3 | 2026-12-29 | Cables: a ship is measured against the cable's route as mapped in OpenStreetMap. Before, the lines were TeleGeography's, which are [stylised](https://www2.telegeography.com/submarine-cable-faqs-frequently-asked-questions): the Svalbard cable was drawn 33 to 112 km from its place in the open sea. Cables without a mapped route are no longer shown or used. Earlier entries were tested again. |
| 2 | 2026-12-29 | Radar: an image that cannot tell (the ship at its edge, or a faint spot) no longer counts as "no ship"; an image without the ship counts only if radar found other ships in it. Cables and pipelines: a crossing between positions more than an hour apart is not counted. Earlier checks and entries were tested again. |
| 1 | 2026-12-29 | First numbered version. Older entries name only the code. |
