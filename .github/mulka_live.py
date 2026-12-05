"""Who is back, from the organisers' Mulka2 Cloud live results, into the site's tracking file (track.json) - so the
tracking page (<competition>/track/) knows on its own who finished, who was disqualified, who did not start.

Runs in the site's own repository (GitHub Actions, .github/workflows/mulka-live.yml, written there by every build):
on a competition day it reads, every two minutes, the live results of each competition of that day that has a Mulka
link (live.json) - one page per class, the server-rendered result list a phone opens - and saves them as the
competition's "Mulka export" in track.json, as an admin's upload of the export from Mulka would. A save is a commit
on top of the site's newest (admins' taps at the finish land there too); only a change is saved.

Standard library only: the site's repository has no other code. publish_site copies this file to .github/.

    python mulka_live.py --site DIR [--minutes 50] [--every 120] [--push]
"""
import argparse
import html
import json
import os
import re
import ssl
import subprocess
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    ISRAEL = ZoneInfo("Asia/Jerusalem")
except Exception:                                   # no time zone data: Israel's winter time
    ISRAEL = timezone(timedelta(hours=2))

TRACK_JSON, LIVE_JSON = "track.json", "live.json"
BY, FILE = "Mulka live", "תוצאות חיות ממולקה"
AGENT = "Mozilla/5.0 (compatible; results-feed)"
LIVE_URL = re.compile(r"^https://(?:[\w-]+\.)*mulka2\.com/cloud/live/[\w./-]*\?(?:.*&)?eventId=([\w-]{6,80})(?:&|$)")

# a name however it was typed - the same rule as publish_site.norm_name and the pages' norm (the tracking page's keys)
NAME_QUOTE = re.compile("['\"׳״‘’“”`´]")
NAME_POINT = re.compile("[֑-ֽֿ-ׇ]")
NAME_DASH = re.compile("[\\-־‐-―−]")


def norm(n):
    t = unicodedata.normalize("NFKC", NAME_QUOTE.sub("", str(n or "")))
    t = NAME_POINT.sub("", "".join(c for c in t if unicodedata.category(c) != "Cf"))
    return " ".join(NAME_QUOTE.sub("", NAME_DASH.sub(" ", t)).lower().split())


def squash(s):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", str(s or ""))).split())


def event_of(url):
    """The event's id in a Mulka live link, or None."""
    m = LIVE_URL.match(str(url or "").strip())
    return m[1] if m else None


def classes_of(page):
    """A result list page -> [(the class's value for classId=, its name)], and the one this page shows (or None)."""
    m = re.search(r'<select[^>]*id="selClassId".*?</select>', page, re.S)
    if not m:
        return [], None
    opts = re.findall(r'<option\s+value="([^"]+)"([^>]*)>([^<]*)</option>', m[0])
    shown = next((v for v, a, _ in opts if "selected" in a), None)
    return [(v, squash(n)) for v, _, n in opts if v.startswith("CLASS_")], shown


def secs(t):
    m = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{2})", t)
    return int(m[1] or 0) * 3600 + int(m[2]) * 60 + int(m[3]) if m else None


STATUS = {"MP": "mp", "DSQ": "mp", "DISQ": "mp", "OT": "mp", "OVT": "mp", "DNF": "dnf", "DNS": "dns"}


def results_of(page):
    """A class's result list -> [(name, status, seconds or None)]: a time is "ok" (back, finished), MP / DSQ / OT "mp"
    (back, disqualified), DNF "dnf" (back), DNS "dns". A row without either (still out, if Mulka lists them) is left
    out: the tracking page has them as out by their start time."""
    out = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S):
        cells = [squash(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(cells) < 4 or not re.fullmatch(r"\(\s*[\w-]*\s*\)", cells[1]):
            continue
        name, res = cells[2], cells[3].upper()
        t = secs(res)
        s = "ok" if t is not None else STATUS.get(res)
        if name and s:
            out.append((name, s, t if s == "ok" else None))
    return out


# jp.mulka2.com's certificate chains up to "Root YR", Let's Encrypt's root of 2026, which not every system trusts yet
# (GitHub's Ubuntu machines did not: "unable to get local issuer certificate"). Root YR's certificate signed by ISRG
# Root X1 - from http://yr.i.lencr.org/, the address the chain itself gives for it - takes the chain on to X1, which
# every system trusts. The certificate is checked as always; no new root is trusted. Valid until 2 September 2032.
ROOT_YR_BY_X1 = """-----BEGIN CERTIFICATE-----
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
-----END CERTIFICATE-----
"""


def _tls():
    ctx = ssl.create_default_context()
    try:
        ctx.load_verify_locations(cadata=ROOT_YR_BY_X1)
    except (ssl.SSLError, ValueError):            # unusable here: the system's own roots alone
        pass
    return ctx


TLS = _tls()


def fetch(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept-Language": "en"})
            with urllib.request.urlopen(req, timeout=20, context=TLS) as r:
                return r.read().decode("utf-8", "replace")
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(3 * (i + 1))


def runners_of(event, get=None, pause=0.3):
    """Every class's results of a Mulka live event -> the tracking file's runners: {key: {n, k, s, t, st}}, keyed
    as the tracking page keys a Mulka export (the name, and the class too: two runners of one name stay two)."""
    get = get or fetch
    base = "https://jp.mulka2.com/cloud/live/result-list.jsp?eventId=" + urllib.parse.quote(event, safe="")
    classes, _ = classes_of(get(base + "&lang=en"))
    if not classes:
        raise ValueError("no classes in the live results (not started, or not a Mulka live event)")
    out = {}
    for value, name in classes:
        time.sleep(pause)
        page = get(f"{base}&classId={value}&lang=en")
        _, shown = classes_of(page)
        if shown is not None and shown != value:      # another class than the one asked for: not taken as this one
            continue
        for n, s, t in results_of(page):
            out[f"{norm(n)}#{norm(name)}"] = {"n": n[:80], "k": name[:40], "s": s, "t": t, "st": None}
    return out


def due(live, today):
    """The competitions of that day with a Mulka live link: {slug: event id}."""
    out = {}
    for s, e in sorted(((live or {}).get("comps") or {}).items()):
        ev = event_of((e or {}).get("url"))
        day = str((e or {}).get("date") or "") or (f"{ev[:4]}-{ev[4:6]}-{ev[6:8]}" if ev and re.match(r"\d{8}", ev) else "")
        if ev and day == today:
            out[s] = ev
    return out


def put(track, slug, runners, at):
    """The runners as the competition's Mulka export in the tracking file (its save counter up by one).
    -> True when that changed anything; the taps at the finish are left as they are."""
    comps = track.setdefault("comps", {})
    if not isinstance(comps, dict):
        return False
    e = comps.get(slug) if isinstance(comps.get(slug), dict) else {}
    was = e.get("mulka") or {}
    if was.get("by") == BY and was.get("runners") == runners:
        return False
    if was and was.get("by") != BY and str(was.get("at") or "") > at:
        return False                    # an admin's upload newer than this read: theirs stays
    e = dict(e, n=int(e.get("n") or 0) + 1 if isinstance(e.get("n"), int) else 1,
             mulka={"at": at, "by": BY, "file": FILE, "runners": runners})
    e.setdefault("manual", {})
    comps[slug] = e
    return True


def _git(site, *args, check=True):
    p = subprocess.run(["git", *args], cwd=site, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and p.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {p.stderr.strip() or p.stdout.strip()}")
    return p


def save(site, updates, push, log=print):
    """updates {slug: runners} -> track.json, as one commit on top of the site's newest (again on top of a newer one)."""
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for attempt in range(6):
        if push:
            _git(site, "fetch", "-q", "origin", "main")
            _git(site, "reset", "-q", "--hard", "origin/main")
        path = os.path.join(site, TRACK_JSON)
        try:
            with open(path, encoding="utf-8") as fh:
                track = json.load(fh)
        except (OSError, ValueError):
            track = {"v": 1, "comps": {}}
        changed = [s for s, rs in updates.items() if put(track, s, rs, at)]
        if not changed:
            return []
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(json.dumps(track, ensure_ascii=False, separators=(",", ":")) + "\n")
        if not push:
            return changed
        _git(site, "add", TRACK_JSON)
        _git(site, "commit", "-q", "-m", "Mulka live results: " + ", ".join(changed))
        if _git(site, "push", "-q", "origin", "HEAD:main", check=False).returncode == 0:
            return changed
        log("the site moved meanwhile - once more, on top of it")
        time.sleep(2 + attempt * 2)
    raise RuntimeError("track.json not saved: the site kept moving")


def israel_today():
    return datetime.now(ISRAEL).strftime("%Y-%m-%d")


QUIET, SLOW = 45 * 60, 600      # no change for 45 minutes (or none yet): read every 10 minutes, not every 2


def quiet(track, slug, now):
    """Nothing new from this competition's live results lately (or nothing yet: before the first finisher)."""
    m = (((track or {}).get("comps") or {}).get(slug) or {}).get("mulka") or {}
    try:
        at = datetime.strptime(str(m.get("at")), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return True
    return m.get("by") != BY or (now - at).total_seconds() > QUIET


def _read(site, name, empty):
    try:
        with open(os.path.join(site, name), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return empty


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    a.add_argument("--site", default=".", help="the site's repository (a clone)")
    a.add_argument("--minutes", type=float, default=0, help="keep reading for this long (0: once)")
    a.add_argument("--every", type=float, default=120, help="seconds between reads")
    a.add_argument("--push", action="store_true", help="commit and push each change")
    o = a.parse_args(argv)
    end, last = time.monotonic() + o.minutes * 60, {}
    while True:
        todo = due(_read(o.site, LIVE_JSON, {}), israel_today())
        if not todo:
            print(f"no competition today ({israel_today()}) with a Mulka live link")
            return 0
        track, updates = _read(o.site, TRACK_JSON, {}), {}
        for s, ev in todo.items():
            if quiet(track, s, datetime.now(timezone.utc)) and time.monotonic() - last.get(s, -1e9) < SLOW:
                continue
            last[s] = time.monotonic()
            try:
                rs = runners_of(ev)
                print(f"{s}: {len(rs)} runners in the live results")
                if rs:                                  # none yet (before the first finisher): nothing to save
                    updates[s] = rs
            except Exception as e:                      # this read failed: the next one may not
                print(f"{s}: live results not read ({e})", file=sys.stderr)
        if updates:
            try:
                changed = save(o.site, updates, o.push)
                print("saved: " + ", ".join(changed) if changed else "no change")
            except Exception as e:
                print(f"not saved ({e})", file=sys.stderr)
        if time.monotonic() + o.every > end:
            return 0
        time.sleep(o.every)
        if o.push:                                       # live.json and track.json as the site has them now
            _git(o.site, "fetch", "-q", "origin", "main", check=False)
            _git(o.site, "reset", "-q", "--hard", "origin/main", check=False)


if __name__ == "__main__":
    sys.exit(main())
