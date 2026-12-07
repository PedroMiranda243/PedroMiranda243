#!/usr/bin/env python3
"""Build the listening stats card (an SVG) shown on the GitHub profile README.

Data comes from the public ListenBrainz API, which needs no key.

Usage:
  python3 listening_card.py --user PedroMiranda243 --out assets/listening-stats.svg
  python3 listening_card.py --sample data.json --out preview.svg

If the account has no listens or no statistics yet, nothing is written.
"""
import argparse
import datetime
import html
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.listenbrainz.org/1/"
EPOCH_2002 = 1009843200

BG = "#0d1117"
BORDER = "#30363d"
LINE = "#21262d"
TEXT = "#c9d1d9"
META = "#8b949e"
ACCENT = "#ff4d4d"
DARK = "#8a0303"
FONT = "'Segoe UI', Ubuntu, 'Helvetica Neue', Arial, sans-serif"
NL = chr(10)

WEEK_RANGES = [
    ("this_week", "THIS WEEK"),
    ("week", "LAST WEEK"),
    ("this_month", "THIS MONTH"),
    ("month", "LAST MONTH"),
]


def get(path, **params):
    """GET a ListenBrainz endpoint. Returns the payload, or None for 204 No Content."""
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "github-profile-listening-card/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.status == 204:
                return None
            body = resp.read()
    except urllib.error.HTTPError as err:
        sys.exit("ListenBrainz returned HTTP " + str(err.code) + " for " + path)
    if not body:
        return None
    return json.loads(body).get("payload")


def fetch(user):
    base = "user/" + urllib.parse.quote(user) + "/"
    stats = "stats/" + base

    count = (get(base + "listen-count") or {}).get("count", 0)
    if not count:
        return None

    artists = get(stats + "artists", range="all_time", count=5)
    releases = get(stats + "releases", range="all_time", count=1)
    recordings = get(stats + "recordings", range="all_time", count=1)
    if not artists:
        return None

    oldest = (get(base + "listens", min_ts=EPOCH_2002, count=1) or {}).get("listens") or []
    since = oldest[0]["listened_at"] if oldest else None

    week_track = None
    for rng, label in WEEK_RANGES:
        top = get(stats + "recordings", range=rng, count=1)
        if top and top.get("recordings"):
            t = top["recordings"][0]
            week_track = {
                "label": label,
                "name": t.get("track_name", ""),
                "artist": t.get("artist_name", ""),
                "plays": int(t.get("listen_count", 0)),
            }
            break

    return {
        "since": since,
        "plays": int(count),
        "artists": int(artists.get("total_artist_count") or 0),
        "albums": int((releases or {}).get("total_release_count") or 0),
        "tracks": int((recordings or {}).get("total_recording_count") or 0),
        "top_artists": [
            {"name": a["artist_name"], "plays": int(a["listen_count"])}
            for a in artists.get("artists", [])
        ],
        "week_track": week_track,
    }


def esc(text):
    return html.escape(str(text), quote=True)


def clip(text, size):
    text = str(text)
    return text if len(text) <= size else text[: size - 1].rstrip() + "…"


def num(value):
    return "{:,}".format(value)


def subline(d, now):
    if not d.get("since"):
        return "{} plays and counting".format(num(d["plays"]))
    since = datetime.datetime.fromtimestamp(d["since"], datetime.timezone.utc)
    days = max(1, (now - since).days)
    return "listening since {} {} {} · ~{} plays a day".format(
        since.day, since.strftime("%b"), since.year, num(round(d["plays"] / days)))


def render(d, now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    width = 520
    height = 384
    out = []
    add = out.append

    add('<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
        'role="img" aria-labelledby="title">'.format(w=width, h=height))
    add('<title id="title">Listening stats</title>')
    add("<style>")
    add("text{font-family:" + FONT + "}")
    add(".brand{font-weight:700;font-size:15px;fill:" + ACCENT + "}")
    add(".head{font-weight:600;font-size:15px;fill:" + TEXT + "}")
    add(".sub{font-size:11px;fill:" + META + "}")
    add(".num{font-weight:700;font-size:20px;fill:" + TEXT + "}")
    add(".lbl{font-weight:600;font-size:9.5px;letter-spacing:1.2px;fill:" + META + "}")
    add(".rank{font-weight:700;font-size:11px;fill:" + ACCENT + "}")
    add(".name{font-weight:600;font-size:12.5px;fill:" + TEXT + "}")
    add(".plays{font-size:11.5px;fill:" + META + "}")
    add(".wk{font-weight:600;font-size:12px;fill:" + TEXT + "}")
    add(".wka{font-size:12px;fill:" + ACCENT + "}")
    add(".fade{opacity:0;animation:fade .6s ease-out forwards}")
    add(".bar{transform-box:fill-box;transform-origin:left center;transform:scaleX(0);"
        "animation:grow 1s cubic-bezier(.2,.8,.2,1) forwards}")
    add("@keyframes fade{to{opacity:1}}")
    add("@keyframes grow{to{transform:scaleX(1)}}")
    add("</style>")
    add("<defs>")
    add('<clipPath id="card"><rect x="0.5" y="0.5" width="{}" height="{}" rx="5"/></clipPath>'.format(
        width - 1, height - 1))
    add('<linearGradient id="barfill" x1="0" x2="1" y1="0" y2="0">'
        '<stop offset="0" stop-color="' + DARK + '"/><stop offset="1" stop-color="' + ACCENT + '"/>'
        "</linearGradient>")
    add("</defs>")

    add('<rect x="0.5" y="0.5" width="{}" height="{}" rx="5" fill="{}" stroke="{}"/>'.format(
        width - 1, height - 1, BG, BORDER))

    # Header
    add('<text x="20" y="34"><tspan class="brand">Listening</tspan>'
        '<tspan class="head" dx="6">Stats</tspan></text>')
    add('<text x="20" y="54" class="sub">{}</text>'.format(esc(subline(d, now))))
    add('<line x1="20" x2="500" y1="70" y2="70" stroke="{}"/>'.format(LINE))

    # Totals
    stats = [("PLAYS", d["plays"]), ("ARTISTS", d["artists"]),
             ("ALBUMS", d["albums"]), ("TRACKS", d["tracks"])]
    for i, (label, value) in enumerate(stats):
        cx = 80 + i * 120
        add('<g class="fade" style="animation-delay:{}ms">'.format(100 + i * 80))
        add('<text x="{}" y="104" text-anchor="middle" class="num">{}</text>'.format(cx, num(value)))
        add('<text x="{}" y="122" text-anchor="middle" class="lbl">{}</text>'.format(cx, label))
        add("</g>")
    add('<line x1="20" x2="500" y1="140" y2="140" stroke="{}"/>'.format(LINE))

    # Top artists
    add('<text x="20" y="164" class="lbl">TOP ARTISTS · ALL TIME</text>')
    add('<text x="500" y="164" text-anchor="end" class="lbl">PLAYS</text>')
    artists = d["top_artists"][:5]
    top_plays = max([a["plays"] for a in artists] or [1]) or 1
    bar_x = 215
    bar_max = 215
    for i, artist in enumerate(artists):
        y = 190 + i * 26
        delay = 350 + i * 110
        bar_w = max(4, round(bar_max * artist["plays"] / top_plays))
        add('<g class="fade" style="animation-delay:{}ms">'.format(delay))
        add('<text x="20" y="{}" class="rank">{:02d}</text>'.format(y, i + 1))
        add('<text x="46" y="{}" class="name">{}</text>'.format(y, esc(clip(artist["name"], 24))))
        add('<rect x="{}" y="{}" width="{}" height="7" rx="3.5" fill="{}"/>'.format(bar_x, y - 8, bar_max, LINE))
        add('<rect class="bar" style="animation-delay:{}ms" x="{}" y="{}" width="{}" height="7" rx="3.5" '
            'fill="url(#barfill)"/>'.format(delay, bar_x, y - 8, bar_w))
        add('<text x="500" y="{}" text-anchor="end" class="plays">{}</text>'.format(y, num(artist["plays"])))
        add("</g>")
    add('<line x1="20" x2="500" y1="312" y2="312" stroke="{}"/>'.format(LINE))

    # Most played track of the week (or month)
    week = d.get("week_track")
    add('<g class="fade" style="animation-delay:950ms">')
    if week:
        add('<text x="20" y="336" class="lbl">{}</text>'.format(esc(week["label"])))
        add('<text x="108" y="336"><tspan class="wk">{}</tspan><tspan class="wka" dx="6">{}</tspan></text>'.format(
            esc(clip(week["name"], 28)), esc(clip(week["artist"], 22))))
        add('<text x="500" y="336" text-anchor="end" class="plays">{} plays</text>'.format(num(week["plays"])))
    else:
        add('<text x="20" y="336" class="lbl">THIS WEEK</text>')
        add('<text x="108" y="336" class="plays">nothing played yet</text>')
    add("</g>")

    # Footer waves, like the profile header and footer
    h = height
    add('<g clip-path="url(#card)">')
    add('<path d="M0 {a} C 140 {b}, 260 {c}, 380 {d} S 520 {e}, 520 {e} L 520 {h} L 0 {h} Z" fill="{col}" '
        'opacity="0.18"/>'.format(a=h - 20, b=h - 40, c=h - 2, d=h - 22, e=h - 30, h=h, col=ACCENT))
    add('<path d="M0 {a} C 120 {b}, 300 {c}, 400 {d} S 520 {e}, 520 {e} L 520 {h} L 0 {h} Z" fill="{col}" '
        'opacity="0.6"/>'.format(a=h - 10, b=h - 26, c=h, d=h - 14, e=h - 18, h=h, col=DARK))
    add("</g>")

    add("</svg>")
    return NL.join(out) + NL


def main():
    parser = argparse.ArgumentParser(description="Render the listening stats card.")
    parser.add_argument("--user", default="PedroMiranda243")
    parser.add_argument("--out", default="assets/listening-stats.svg")
    parser.add_argument("--sample", help="render from a JSON file instead of calling the API")
    args = parser.parse_args()

    if args.sample:
        with open(args.sample, encoding="utf-8") as fh:
            data = json.load(fh)
    else:
        data = fetch(args.user)
        if data is None:
            print("No listens or statistics on ListenBrainz yet; leaving the card as it is.")
            return

    svg = render(data)
    folder = os.path.dirname(args.out)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(svg)
    print("wrote", args.out)


if __name__ == "__main__":
    main()
