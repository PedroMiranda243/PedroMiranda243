#!/usr/bin/env python3
"""Build the listening stats card (an SVG) shown on the GitHub profile README.

Data comes from the public ListenBrainz API, which needs no key.

Usage:
  python3 listening_card.py --user PedroMiranda243 --layout side --out assets/listening-stats.svg
  python3 listening_card.py --sample data.json --out preview.svg

Layouts: full (520x384), side (310x431, sits beside the 520x431 Spotify card),
compact (520x248, a short card for under it).

Statistics come from ListenBrainz when it has calculated them. Until it has (it does that
once a day, and a large import can take longer), the card is counted here straight from the
listen history instead, so it never goes stale. With no listens at all, nothing is written.

With --history FILE the counted history is kept in FILE between runs, so a run only has to read
the listens that came in since the last one (the workflow keeps that file in the Actions cache).

When ListenBrainz does not answer properly, even after waiting and trying again, the card is
left as it is and the run still ends well: a bad hour at ListenBrainz is not an error here.
"""
import argparse
import collections
import datetime
import html
import http.client
import json
import math
import os
import sys
import time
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


class ListenBrainzDown(Exception):
    """ListenBrainz kept failing to answer properly, even after waiting and trying again."""


WAITS = (5, 10, 20, 30, 45, 60, 60)


def request(path, **params):
    """GET a ListenBrainz endpoint. Returns (payload or None for 204 No Content, headers).

    Waits and tries again when rate limited (429), when the server hiccups (5xx), when the
    connection drops, and when the answer is empty or not JSON (an error page, a cut-off body).
    Raises ListenBrainzDown when it still has no proper answer after the last try."""
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "User-Agent": "github-profile-listening-card/1.2",
        "Accept": "application/json",
    })
    problem = "no answer"
    for attempt, wait in enumerate(WAITS, 1):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                headers = resp.headers
                if resp.status == 204:
                    return None, headers
                body = resp.read()
                kind = resp.headers.get("Content-Type", "?")
            if not body.strip():
                raise ValueError("empty answer (HTTP {}, {})".format(resp.status, kind))
            try:
                return json.loads(body).get("payload"), headers
            except ValueError:
                start = body[:80].decode("utf-8", "replace").split()
                raise ValueError("answer is not JSON (HTTP {}, {}): {}".format(
                    resp.status, kind, " ".join(start)[:80]))
        except urllib.error.HTTPError as err:
            if err.code == 429:
                wait = min(int(err.headers.get("X-RateLimit-Reset-In") or 0) + 1, 60)
            elif err.code < 500:
                sys.exit("ListenBrainz returned HTTP " + str(err.code) + " for " + path)
            problem = "HTTP " + str(err.code)
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as err:
            problem = str(err) or type(err).__name__
        print("ListenBrainz, try {}/{} for {}: {}; waiting {}s".format(
            attempt, len(WAITS), path, problem, wait), flush=True)
        time.sleep(wait)
    raise ListenBrainzDown(problem + " for " + path)


def get(path, **params):
    return request(path, **params)[0]


def listens(user):
    """Every listen of the user, newest first, read 1000 at a time.

    Pages overlap by one second so that listens sharing a timestamp at the edge of a page are
    not lost; the overlap is dropped again by remembering what was already seen there."""
    path = "user/" + urllib.parse.quote(user) + "/listens"
    max_ts = int(time.time()) + 60
    edge = set()

    def key(item):
        meta = item.get("track_metadata") or {}
        return (item.get("listened_at"), item.get("recording_msid")
                or (meta.get("track_name"), meta.get("artist_name")))

    while True:
        payload, headers = request(path, count=1000, max_ts=max_ts)
        page = (payload or {}).get("listens") or []
        fresh = [item for item in page if key(item) not in edge]
        if not fresh:
            return
        for item in fresh:
            yield item
        last = page[-1]["listened_at"]
        edge = {key(item) for item in page if item["listened_at"] == last}
        max_ts = last + 1
        if int(headers.get("X-RateLimit-Remaining") or 10) <= 1:
            time.sleep(int(headers.get("X-RateLimit-Reset-In") or 1) + 1)


OVERLAP = 3600  # read back one hour past the newest counted listen, in case some came in late


def listen_key(item):
    meta = item.get("track_metadata") or {}
    return "{}|{}".format(item.get("listened_at"), item.get("recording_msid") or
                          (meta.get("track_name") or "") + NL + (meta.get("artist_name") or ""))


def load_history(path, user):
    """The history counted on an earlier run, or None to count it all again."""
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
        if state.get("version") != 1 or state.get("user") != user or not state.get("newest"):
            return None
        return {
            "newest": int(state["newest"]),
            "oldest": state.get("oldest"),
            "seen": int(state.get("seen") or 0),
            "artists": collections.Counter(state.get("artists") or {}),
            "releases": set(state.get("releases") or []),
            "tracks": set(state.get("tracks") or []),
            "recent": [tuple(r) for r in state.get("recent") or []],
        }
    except (OSError, ValueError, TypeError, KeyError):
        print("The saved history could not be read; counting it all again.")
        return None


def save_history(path, user, state):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    data = {
        "version": 1,
        "user": user,
        "newest": state["newest"],
        "oldest": state["oldest"],
        "seen": state["seen"],
        "artists": dict(state["artists"]),
        "releases": sorted(state["releases"]),
        "tracks": sorted(state["tracks"]),
        "recent": state["recent"],
    }
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(path + ".tmp", path)


def from_history(user, plays, now=None, history=None):
    """The same numbers as the card shows, counted from the raw listen history.

    With a history file from an earlier run, only the listens newer than it are read."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    monday = (now - datetime.timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    this_week = monday.timestamp()
    last_week = (monday - datetime.timedelta(days=7)).timestamp()

    state = load_history(history, user)
    full = state is None
    if full:
        state = {"newest": 0, "oldest": None, "seen": 0, "artists": collections.Counter(),
                 "releases": set(), "tracks": set(), "recent": []}
    known = {r[1] for r in state["recent"]}
    stop = state["newest"] - OVERLAP if not full else None

    added = 0
    for item in listens(user):
        ts = item["listened_at"]
        if stop is not None and ts < stop:
            break
        key = listen_key(item)
        if key in known:
            continue
        known.add(key)
        added += 1
        meta = item.get("track_metadata") or {}
        artist = meta.get("artist_name") or ""
        track = meta.get("track_name") or ""
        release = meta.get("release_name") or ""
        if artist:
            state["artists"][artist] += 1
        if release:
            state["releases"].add(release.lower() + NL + artist.lower())
        if track:
            state["tracks"].add(track.lower() + NL + artist.lower())
        state["oldest"] = ts if state["oldest"] is None else min(state["oldest"], ts)
        state["newest"] = max(state["newest"], ts)
        state["seen"] += 1
        if ts >= last_week - OVERLAP:
            state["recent"].append((ts, key, track, artist))

    if full:
        print("Counted", added, "listens from the history.")
    else:
        print("Counted", added, "new listens;", state["seen"], "in all.")

    state["recent"] = [r for r in state["recent"] if r[0] >= last_week - OVERLAP]
    # Most played track of the week; on a tie, the one played last.
    weeks = {"THIS WEEK": {}, "LAST WEEK": {}}
    for ts, _key, track, artist in state["recent"]:
        label = "THIS WEEK" if ts >= this_week else "LAST WEEK" if ts >= last_week else None
        if label:
            n, last = weeks[label].get((track, artist), (0, 0))
            weeks[label][(track, artist)] = (n + 1, max(last, ts))
    week_track = None
    for label in ("THIS WEEK", "LAST WEEK"):
        if weeks[label]:
            (track, artist), (n, _last) = max(weeks[label].items(), key=lambda kv: (kv[1], kv[0]))
            week_track = {"label": label, "name": track, "artist": artist, "plays": n}
            break

    if history and state["seen"]:
        save_history(history, user, state)

    return {
        "since": state["oldest"],
        "plays": int(plays),
        "artists": len(state["artists"]),
        "albums": len(state["releases"]),
        "tracks": len(state["tracks"]),
        "top_artists": [{"name": a, "plays": n} for a, n in
                        sorted(state["artists"].items(), key=lambda kv: (-kv[1], kv[0].casefold(), kv[0]))[:5]],
        "week_track": week_track,
    }


def fetch(user, history=None):
    base = "user/" + urllib.parse.quote(user) + "/"
    stats = "stats/" + base

    count = (get(base + "listen-count") or {}).get("count", 0)
    if not count:
        return None

    artists = get(stats + "artists", range="all_time", count=5)
    if not artists:
        print("ListenBrainz has not calculated the statistics yet; counting them from the history.")
        return from_history(user, count, history=history)
    releases = get(stats + "releases", range="all_time", count=1)
    recordings = get(stats + "recordings", range="all_time", count=1)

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


def open_card(add, width, height):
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
    add(".sm{font-size:11.5px}")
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


def dot_waves(add, width, h):
    """A band of dotted waves along the bottom, in the same style and position as the
    footer of the Spotify card, so the two cards match side by side.

    Five strands of dots on a 6.6 px grid; the middle strand is the shortest and brightest,
    the outer ones longer and fainter, so the band fades out towards both edges."""
    cy = h - 19.5
    step = 6.6
    centre = width / 2.0
    half = int((centre - 22) // step)
    strands = [(0.5, 0.42), (0.4, 0.66), (0.3, 0.84), (0.2, 0.95), (0.1, 1.0)]
    add('<g stroke="{}" stroke-width="1.7" stroke-linecap="round" fill="none">'.format(META))
    for k, (opacity, share) in enumerate(strands):
        n = int(round(half * share))
        dots = []
        for i in range(-n, n + 1):
            x = centre + i * step
            y = (cy
                 + 5.4 * math.sin(x / 42.0 + k * 1.3)
                 + 2.8 * math.sin(x / 23.0 - k * 0.95))
            dots.append("M{:.1f} {:.1f}h.01".format(x, y))
        add('<path opacity="{}" d="{}"/>'.format(opacity, "".join(dots)))
    add("</g>")


def render_full(d, now):
    width = 520
    height = 384
    out = []
    add = out.append
    open_card(add, width, height)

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

    dot_waves(add, width, height)
    add("</svg>")
    return NL.join(out) + NL


def render_side(d, now):
    """Narrow card, the same height as the Spotify card, to sit beside it."""
    width = 310
    height = 431
    out = []
    add = out.append
    open_card(add, width, height)
    right = width - 20

    add('<text x="20" y="32"><tspan class="brand">Listening</tspan>'
        '<tspan class="head" dx="6">Stats</tspan></text>')
    add('<text x="20" y="50" class="sub">{}</text>'.format(esc(subline(d, now))))
    add('<line x1="20" x2="{}" y1="64" y2="64" stroke="{}"/>'.format(right, LINE))

    stats = [("PLAYS", d["plays"]), ("ARTISTS", d["artists"]),
             ("ALBUMS", d["albums"]), ("TRACKS", d["tracks"])]
    for i, (label, value) in enumerate(stats):
        cx = 87 if i % 2 == 0 else 223
        y = 94 + (i // 2) * 46
        add('<g class="fade" style="animation-delay:{}ms">'.format(100 + i * 80))
        add('<text x="{}" y="{}" text-anchor="middle" class="num">{}</text>'.format(cx, y, num(value)))
        add('<text x="{}" y="{}" text-anchor="middle" class="lbl">{}</text>'.format(cx, y + 17, label))
        add("</g>")
    add('<line x1="20" x2="{}" y1="170" y2="170" stroke="{}"/>'.format(right, LINE))

    add('<text x="20" y="192" class="lbl">TOP ARTISTS · ALL TIME</text>')
    artists = d["top_artists"][:5]
    top_plays = max([a["plays"] for a in artists] or [1]) or 1
    bar_x = 42
    bar_max = right - bar_x
    for i, artist in enumerate(artists):
        y = 216 + i * 28
        delay = 350 + i * 110
        bar_w = max(4, round(bar_max * artist["plays"] / top_plays))
        add('<g class="fade" style="animation-delay:{}ms">'.format(delay))
        add('<text x="20" y="{}" class="rank">{:02d}</text>'.format(y, i + 1))
        add('<text x="{}" y="{}" class="name">{}</text>'.format(bar_x, y, esc(clip(artist["name"], 24))))
        add('<text x="{}" y="{}" text-anchor="end" class="plays">{}</text>'.format(right, y, num(artist["plays"])))
        add('<rect x="{}" y="{}" width="{}" height="3" rx="1.5" fill="{}"/>'.format(bar_x, y + 6, bar_max, LINE))
        add('<rect class="bar" style="animation-delay:{}ms" x="{}" y="{}" width="{}" height="3" rx="1.5" '
            'fill="url(#barfill)"/>'.format(delay, bar_x, y + 6, bar_w))
        add("</g>")
    add('<line x1="20" x2="{}" y1="348" y2="348" stroke="{}"/>'.format(right, LINE))

    week = d.get("week_track")
    add('<g class="fade" style="animation-delay:950ms">')
    if week:
        add('<text x="20" y="370" class="lbl">{}</text>'.format(esc(week["label"])))
        add('<text x="{}" y="370" text-anchor="end" class="plays">{} plays</text>'.format(right, num(week["plays"])))
        add('<text x="20" y="389"><tspan class="wk">{}</tspan><tspan class="wka" dx="6">{}</tspan></text>'.format(
            esc(clip(week["name"], 22)), esc(clip(week["artist"], 16))))
    else:
        add('<text x="20" y="370" class="lbl">THIS WEEK</text>')
        add('<text x="20" y="389" class="plays">nothing played yet</text>')
    add("</g>")

    dot_waves(add, width, height)
    add("</svg>")
    return NL.join(out) + NL


def render_compact(d, now):
    """Short, wide card for under the Spotify card: totals on the left, top artists on the right."""
    width = 520
    height = 248
    out = []
    add = out.append
    open_card(add, width, height)

    add('<text x="20" y="32"><tspan class="brand">Listening</tspan>'
        '<tspan class="head" dx="6">Stats</tspan></text>')
    add('<text x="500" y="32" text-anchor="end" class="sub">{}</text>'.format(esc(subline(d, now))))
    add('<line x1="20" x2="500" y1="48" y2="48" stroke="{}"/>'.format(LINE))

    stats = [("PLAYS", d["plays"]), ("ARTISTS", d["artists"]),
             ("ALBUMS", d["albums"]), ("TRACKS", d["tracks"])]
    for i, (label, value) in enumerate(stats):
        cx = 62 if i % 2 == 0 else 158
        y = 86 + (i // 2) * 52
        add('<g class="fade" style="animation-delay:{}ms">'.format(100 + i * 80))
        add('<text x="{}" y="{}" text-anchor="middle" class="num">{}</text>'.format(cx, y, num(value)))
        add('<text x="{}" y="{}" text-anchor="middle" class="lbl">{}</text>'.format(cx, y + 17, label))
        add("</g>")
    add('<line x1="210" x2="210" y1="62" y2="170" stroke="{}"/>'.format(LINE))

    add('<text x="226" y="72" class="lbl">TOP ARTISTS · ALL TIME</text>')
    add('<text x="500" y="72" text-anchor="end" class="lbl">PLAYS</text>')
    artists = d["top_artists"][:5]
    top_plays = max([a["plays"] for a in artists] or [1]) or 1
    bar_x = 388
    bar_max = 60
    for i, artist in enumerate(artists):
        y = 96 + i * 19
        delay = 350 + i * 110
        bar_w = max(3, round(bar_max * artist["plays"] / top_plays))
        add('<g class="fade" style="animation-delay:{}ms">'.format(delay))
        add('<text x="226" y="{}" class="rank">{:02d}</text>'.format(y, i + 1))
        add('<text x="248" y="{}" class="name sm">{}</text>'.format(y, esc(clip(artist["name"], 21))))
        add('<rect x="{}" y="{}" width="{}" height="5" rx="2.5" fill="{}"/>'.format(bar_x, y - 6, bar_max, LINE))
        add('<rect class="bar" style="animation-delay:{}ms" x="{}" y="{}" width="{}" height="5" rx="2.5" '
            'fill="url(#barfill)"/>'.format(delay, bar_x, y - 6, bar_w))
        add('<text x="500" y="{}" text-anchor="end" class="plays">{}</text>'.format(y, num(artist["plays"])))
        add("</g>")
    add('<line x1="20" x2="500" y1="184" y2="184" stroke="{}"/>'.format(LINE))

    week = d.get("week_track")
    add('<g class="fade" style="animation-delay:950ms">')
    if week:
        add('<text x="20" y="206" class="lbl">{}</text>'.format(esc(week["label"])))
        add('<text x="108" y="206"><tspan class="wk">{}</tspan><tspan class="wka" dx="6">{}</tspan></text>'.format(
            esc(clip(week["name"], 28)), esc(clip(week["artist"], 22))))
        add('<text x="500" y="206" text-anchor="end" class="plays">{} plays</text>'.format(num(week["plays"])))
    else:
        add('<text x="20" y="206" class="lbl">THIS WEEK</text>')
        add('<text x="108" y="206" class="plays">nothing played yet</text>')
    add("</g>")

    dot_waves(add, width, height)
    add("</svg>")
    return NL.join(out) + NL


LAYOUTS = {"full": render_full, "side": render_side, "compact": render_compact}


def render(d, now=None, layout="full"):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return LAYOUTS[layout](d, now)


def main():
    parser = argparse.ArgumentParser(description="Render the listening stats card.")
    parser.add_argument("--user", default="PedroMiranda243")
    parser.add_argument("--out", default="assets/listening-stats.svg")
    parser.add_argument("--sample", help="render from a JSON file instead of calling the API")
    parser.add_argument("--history", help="file that keeps the counted listen history between runs")
    parser.add_argument("--layout", choices=sorted(LAYOUTS), default="full",
                        help="full: 520x384 card; side: 310x431, to sit beside the Spotify card; "
                             "compact: 520x248, short card for under it")
    args = parser.parse_args()

    if args.sample:
        with open(args.sample, encoding="utf-8") as fh:
            data = json.load(fh)
    else:
        try:
            data = fetch(args.user, history=args.history)
        except ListenBrainzDown as err:
            print("::warning title=Listening stats card::ListenBrainz did not answer properly ({}). "
                  "The card was left as it is; the next run tries again.".format(err))
            return
        if data is None:
            print("No listens on ListenBrainz yet; leaving the card as it is.")
            return

    svg = render(data, layout=args.layout)
    folder = os.path.dirname(args.out)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(svg)
    print("wrote", args.out)


if __name__ == "__main__":
    main()
