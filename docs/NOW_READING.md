# "Now reading" API (Home Assistant, e-paper, dashboards)

A small read-only API that tells a home display what you are reading now and how far you are, with the cover.
It reads the database and the stored cover thumbnails only, so polling it every minute never wakes the library
disks.

## Quick start (3 steps)

1. In RealLibrary open **Account → Reading apps** and create a key for the device, e.g. "Kitchen screen". Copy
   it right away: it is shown only once.
2. The app shows two addresses with the key in them:
   - what you are reading: `http://<host>:8080/api/now-reading?key=<key>`
   - its cover: `http://<host>:8080/api/now-reading/cover?key=<key>`
3. Put them where you want to see them:
   - **Home Assistant**: the first address as a REST sensor (title and percent), the second as a Generic Camera
     still image (the cover). Copy the example in [Home Assistant](#home-assistant) below and replace the key.
   - **E-paper screen or a browser**: the cover address with `&gray=1&width=<screen width>` gives a
     black-and-white cover.

You will see, for example, "Example Saga Vol. 22 — page 3 of 188 — 2 %" with the cover. To unplug a
device, revoke its key in the same place.

## Key

Create a device key in **Account → Reading apps** (the same keys as OPDS; one per device, revoke any time). The
key can be passed as:

- `?key=<key>` in the address (simplest for Home Assistant and image URLs),
- the header `X-Api-Key: <key>`,
- the header `Authorization: Bearer <key>`.

Keys in addresses are masked in the app's logs.

## Endpoints

`GET /api/now-reading?key=<key>&limit=5`

```json
{
  "user": "reader",
  "current": {
    "id": 78,
    "title": "Example Saga Vol. 12 — The Hidden Name",
    "series": "Example Saga",
    "number": "12",
    "issue_title": "The Hidden Name",
    "format": "manga",
    "file_type": "CBZ",
    "library": "Manga",
    "kind": "manga",
    "page": 87,
    "page_count": 196,
    "percent": 44,
    "completed": false,
    "last_read_at": "2026-10-29T18:02:11Z",
    "series_progress": {"read": 11, "total": 22},
    "cover_url": "http://<host>:8080/api/now-reading/cover/78?key=…",
    "web_url": "http://<host>:8080/comic/78"
  },
  "reading": [ … the same fields, every comic or book still in progress, most recent first … ]
}
```

- `current` is the item read most recently, also when it was just finished (`completed: true`); `null` before
  anything was read.
- `reading` lists the items still in progress (`limit`, 1–20, default 5).
- `page` is 1-based; for an EPUB it counts chapters. `percent` is 100 for a finished item.
- `cover_url` carries the key only when you passed it in the address.

`GET /api/now-reading/cover?key=<key>` — the cover of `current` (one fixed address for a camera or image entity).
`GET /api/now-reading/cover/<id>?key=<key>` — the cover of any comic or book.

Options: `width=32…480` (the stored thumbnail is 480 px wide), `gray=1` (grayscale, for e-paper),
`format=jpeg` (default) or `format=png`.

## Home Assistant

Put the key in `secrets.yaml` and use the REST integration (`configuration.yaml`):

```yaml
# secrets.yaml
reallibrary_now_reading: "http://<host>:8080/api/now-reading?key=rc_…"
```

```yaml
# configuration.yaml
rest:
  - resource: !secret reallibrary_now_reading
    scan_interval: 300
    sensor:
      - name: "Now reading"
        value_template: "{{ value_json.current.title if value_json.current else 'Nothing' }}"
        json_attributes_path: "$.current"
        json_attributes:
          - series
          - number
          - page
          - page_count
          - percent
          - completed
          - last_read_at
          - series_progress
          - cover_url
      - name: "Now reading progress"
        value_template: "{{ value_json.current.percent if value_json.current else 0 }}"
        unit_of_measurement: "%"
```

For the cover, add a **Generic Camera** (Settings → Devices & services → Add integration → Generic Camera) with
the still image URL `http://<host>:8080/api/now-reading/cover?key=rc_…&width=300` and no stream URL. A
picture card or picture-entity card can then show it next to the two sensors.

Check the Home Assistant documentation of the REST and Generic Camera integrations for the options of your
version; the examples above use the basic, long-standing ones.

## E-paper

Poll `/api/now-reading` for the text and `/api/now-reading/cover?width=<panel width>&gray=1&format=png` for the
image (a grayscale PNG is easy to dither on the device). Every few minutes is plenty: the answer changes only
when a page is turned in the reader.
