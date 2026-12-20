#!/usr/bin/env python3
"""BirdPi Wall: a read-only kiosk dashboard that sits next to BirdNET-Pi.

- Reads BirdNET-Pi's SQLite database in read-only mode (never writes to it).
- Serves a single full-screen page plus a small JSON API.
- Fetches one photo per species (Wikipedia first, Flickr if a key is configured)
  and caches it on disk so it is downloaded only once.

Uses only the Python standard library, so nothing extra needs to be installed.
Settings come from environment variables (see the systemd unit / README).
"""

import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATIC_DIR = HERE / "static"

HOME = Path.home()
DB_PATH = Path(os.environ.get("BIRDPI_DB", HOME / "BirdNET-Pi/scripts/birds.db"))
BIRDNET_CONF = Path(os.environ.get("BIRDNET_CONF", "/etc/birdnet/birdnet.conf"))
CACHE_DIR = Path(os.environ.get("BIRDPI_CACHE", HERE / "cache"))
PORT = int(os.environ.get("BIRDPI_PORT", "8090"))
HOST = os.environ.get("BIRDPI_HOST", "0.0.0.0")
NEW_DAYS = int(os.environ.get("BIRDPI_NEW_DAYS", "7"))          # how long a first-ever bird stays "NEW"
RARE_MAX_DAYS = int(os.environ.get("BIRDPI_RARE_MAX_DAYS", "3"))  # heard on this many days or fewer = rare
MIN_CONFIDENCE = float(os.environ.get("BIRDPI_MIN_CONFIDENCE", "0"))  # extra filter on top of BirdNET-Pi's own
QUIET_MINUTES = float(os.environ.get("BIRDPI_QUIET_MINUTES", "15"))  # "just heard" banner only after this long without that bird
IMAGE_RETRY_SECONDS = 24 * 3600  # if no photo exists for a species, try again after a day
IMAGE_ERROR_RETRY_SECONDS = 3600  # if the internet or the photo site failed, try again after an hour

USER_AGENT = "BirdPiWall/1.0 (home kiosk dashboard; https://github.com/Nachtzuster/BirdNET-Pi)"

AUDIO_TYPES = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".flac": "audio/flac", ".ogg": "audio/ogg",
               ".m4a": "audio/mp4", ".png": "image/png"}

IMG_DIR = CACHE_DIR / "images"
IMG_DIR.mkdir(parents=True, exist_ok=True)

RANGES = {"today": 0, "week": 6, "month": 29, "all": None}


def _norm(name):
    return re.sub(r"[^a-z]", "", (name or "").lower())


def load_wingspan():
    """The 170 birds in the Wingspan base game: names, habitats and wingspan in cm."""
    cards = []
    try:
        for line in (HERE / "wingspan_core.txt").read_text().splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.split("|")] + ["", ""]
            sci, com, hab, cm = parts[:4]
            cards.append({
                "sci": sci,
                "name": com,
                "habitats": [h for h in hab.split(",") if h],
                "wingspan_cm": int(cm) if cm.isdigit() else None,
            })
    except OSError:
        pass
    return cards


WINGSPAN_CARDS = load_wingspan()
# Match on either name, since bird names are sometimes reclassified.
WINGSPAN_NAMES = {_norm(c["sci"]): c["name"] for c in WINGSPAN_CARDS}
WINGSPAN = {_norm(n) for c in WINGSPAN_CARDS for n in (c["sci"], c["name"])} - {""}


# ---------------------------------------------------------------- helpers

def read_birdnet_conf():
    """Read simple KEY=value pairs from birdnet.conf (if readable)."""
    conf = {}
    try:
        for line in BIRDNET_CONF.read_text(errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            conf[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return conf


def slug(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:100] or "unknown"


def db_connect():
    uri = "file:{}?mode=ro".format(urllib.parse.quote(str(DB_PATH)))
    con = sqlite3.connect(uri, uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def http_get(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ---------------------------------------------------------------- data

def species_summary(range_key):
    """One row per species seen in the range, with rare/new flags."""
    days_back = RANGES.get(range_key, 0)
    today = date.today()
    since = None if days_back is None else (today - timedelta(days=days_back)).isoformat()

    con = db_connect()
    try:
        # All-time stats per species: first date ever and number of distinct days heard.
        lifetime = {}
        for r in con.execute(
            "SELECT Sci_Name, MIN(Date) AS first_date, COUNT(DISTINCT Date) AS days_heard "
            "FROM detections WHERE Confidence >= ? GROUP BY Sci_Name",
            (MIN_CONFIDENCE,),
        ):
            lifetime[r["Sci_Name"]] = (r["first_date"], r["days_heard"])

        where = "Confidence >= ?"
        params = [MIN_CONFIDENCE]
        if since:
            where += " AND Date >= ?"
            params.append(since)
        rows = con.execute(
            "SELECT Sci_Name, MAX(Com_Name) AS Com_Name, COUNT(*) AS n, "
            "MAX(Date || ' ' || Time) AS last_seen, MAX(Confidence) AS best "
            "FROM detections WHERE " + where + " GROUP BY Sci_Name",
            params,
        ).fetchall()
        total = con.execute(
            "SELECT COUNT(*) FROM detections WHERE " + where, params
        ).fetchone()[0]
    finally:
        con.close()

    new_cutoff = (today - timedelta(days=NEW_DAYS - 1)).isoformat()
    out = []
    for r in rows:
        first_date, days_heard = lifetime.get(r["Sci_Name"], (None, 0))
        is_new = bool(first_date and first_date >= new_cutoff)
        out.append({
            "sci": r["Sci_Name"],
            "name": r["Com_Name"],
            "count": r["n"],
            "last_seen": r["last_seen"],
            "first_seen": first_date,
            "days_heard": days_heard,
            "new": is_new,
            # A brand-new bird is shown as NEW rather than also as rare.
            "rare": (not is_new) and days_heard <= RARE_MAX_DAYS,
            "wingspan": _norm(r["Sci_Name"]) in WINGSPAN or _norm(r["Com_Name"]) in WINGSPAN,
            "image": "/img/" + urllib.parse.quote(r["Sci_Name"]),
        })
    # New birds first, then rare, then the most recently heard.
    out.sort(key=lambda s: s["last_seen"] or "", reverse=True)
    out.sort(key=lambda s: (not s["new"], not s["rare"]))
    return {
        "range": range_key,
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total_detections": total,
        "species_count": len(out),
        "new_days": NEW_DAYS,
        "rare_max_days": RARE_MAX_DAYS,
        "species": out,
    }


def wingspan_collection():
    """Every Wingspan base-game bird, marking the ones BirdNET-Pi has heard (and when first)."""
    con = db_connect()
    try:
        heard = con.execute(
            "SELECT Sci_Name, MAX(Com_Name) AS Com_Name, MIN(Date) AS first_date "
            "FROM detections WHERE Confidence >= ? GROUP BY Sci_Name",
            (MIN_CONFIDENCE,),
        ).fetchall()
    finally:
        con.close()
    found = {}
    for r in heard:
        for n in (r["Sci_Name"], r["Com_Name"]):
            key = _norm(n)
            # Keep the earliest date if a bird shows up under two names.
            if key and (key not in found or r["first_date"] < found[key]["first_date"]):
                found[key] = {"sci": r["Sci_Name"], "first_date": r["first_date"]}

    new_cutoff = (date.today() - timedelta(days=NEW_DAYS - 1)).isoformat()
    out = []
    for c in WINGSPAN_CARDS:
        hits = [found[k] for k in (_norm(c["sci"]), _norm(c["name"])) if k in found]
        hit = min(hits, key=lambda h: h["first_date"]) if hits else None
        # A heard bird uses BirdNET-Pi's own name, so its photo and recordings match the other tabs.
        sci = hit["sci"] if hit else c["sci"]
        out.append({
            "sci": sci,
            "name": c["name"],
            "habitats": c["habitats"],
            "wingspan_cm": c["wingspan_cm"],
            "collected": bool(hit),
            "first_seen": hit["first_date"] if hit else None,
            "new": bool(hit and hit["first_date"] >= new_cutoff),
            "image": "/img/" + urllib.parse.quote(sci),
        })
    out.sort(key=lambda b: b["name"].lower())
    return {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total": len(out),
        "collected": sum(b["collected"] for b in out),
        "birds": out,
    }


def recent_detections(since):
    """Detections after `since` ("YYYY-MM-DD HH:MM:SS"), oldest first, for the "just heard" banner.

    Each one is marked `arrival` when that species had not been heard for QUIET_MINUTES before it,
    so a bird calling from a tree all afternoon gives one banner when it arrives, not hundreds.
    With no `since`, only returns the newest detection's time, so the page knows where to start.
    """
    con = db_connect()
    try:
        last = con.execute(
            "SELECT MAX(Date || ' ' || Time) FROM detections WHERE Confidence >= ?", (MIN_CONFIDENCE,)
        ).fetchone()[0]
        if not since or not last:
            return {"cursor": last, "quiet_minutes": QUIET_MINUTES, "detections": []}
        try:
            start = datetime.strptime(since, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return {"cursor": last, "quiet_minutes": QUIET_MINUTES, "detections": []}
        # Look back far enough to know whether each new detection's bird was already around.
        lookback = (start - timedelta(minutes=QUIET_MINUTES)).strftime("%Y-%m-%d %H:%M:%S")
        rows = con.execute(
            "SELECT Date, Time, Sci_Name, Com_Name, Confidence FROM detections "
            "WHERE Date >= ? AND Confidence >= ? AND (Date || ' ' || Time) > ? "
            "ORDER BY Date, Time",
            (lookback[:10], MIN_CONFIDENCE, lookback),
        ).fetchall()
        new_species = [r["Sci_Name"] for r in rows if r["Date"] + " " + r["Time"] > since]
        first = {}
        if new_species:
            uniq = sorted(set(new_species))
            q = "SELECT Sci_Name, MIN(Date) FROM detections WHERE Confidence >= ? AND Sci_Name IN ({}) GROUP BY Sci_Name"
            first = dict(con.execute(q.format(",".join("?" * len(uniq))), [MIN_CONFIDENCE] + uniq).fetchall())
    finally:
        con.close()

    new_cutoff = (date.today() - timedelta(days=NEW_DAYS - 1)).isoformat()
    quiet = timedelta(minutes=QUIET_MINUTES)
    prev = {}  # species -> time it was last heard
    out = []
    for r in rows:
        stamp = r["Date"] + " " + r["Time"]
        try:
            t = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        before = prev.get(r["Sci_Name"])
        prev[r["Sci_Name"]] = t
        if stamp <= since:
            continue
        out.append({
            "sci": r["Sci_Name"],
            "name": r["Com_Name"],
            "when": stamp,
            "confidence": round(float(r["Confidence"]) * 100),
            "arrival": before is None or t - before >= quiet,
            "new": bool(first.get(r["Sci_Name"]) and first[r["Sci_Name"]] >= new_cutoff),
            "wingspan": _norm(r["Sci_Name"]) in WINGSPAN or _norm(r["Com_Name"]) in WINGSPAN,
            "image": "/img/" + urllib.parse.quote(r["Sci_Name"]),
        })
    return {"cursor": max(last, since), "quiet_minutes": QUIET_MINUTES, "detections": out[-100:]}


# ---------------------------------------------------------------- images

_img_locks = {}
_img_locks_guard = threading.Lock()


def _lock_for(key):
    with _img_locks_guard:
        return _img_locks.setdefault(key, threading.Lock())


class FetchError(Exception):
    """A temporary problem (offline, rate limited); try again later."""


_fetch_guard = threading.Lock()  # one download at a time, to be polite to the photo sites


def fetch_wikipedia(sci, com):
    for title in (sci, com):
        if not title:
            continue
        url = "https://en.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(title.replace(" ", "_"))
        try:
            data = json.loads(http_get(url))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue
            raise FetchError(e)
        except (OSError, ValueError) as e:
            raise FetchError(e)
        src = (data.get("thumbnail") or {}).get("source") or (data.get("originalimage") or {}).get("source")
        if src:
            page = (data.get("content_urls") or {}).get("desktop", {}).get("page", "")
            # Prefer a 960px thumbnail (a standard Wikimedia size): sharp on an iPad, small on disk.
            big = re.sub(r"/(\d+)px-", "/960px-", src)
            return [big, src] if big != src else [src], {"credit": "Wikipedia", "link": page}
    return None, None


def fetch_flickr(sci, com, api_key):
    if not api_key:
        return None, None
    q = urllib.parse.urlencode({
        "method": "flickr.photos.search", "api_key": api_key, "text": com or sci,
        "sort": "relevance", "per_page": 5, "media": "photos", "content_type": 1,
        "license": "1,2,3,4,5,6,9,10", "extras": "owner_name,url_c,url_z",
        "format": "json", "nojsoncallback": 1,
    })
    try:
        data = json.loads(http_get("https://api.flickr.com/services/rest/?" + q))
        for p in data.get("photos", {}).get("photo", []):
            src = p.get("url_c") or p.get("url_z")
            if src:
                return [src], {"credit": "Flickr / " + p.get("ownername", ""),
                             "link": "https://www.flickr.com/photos/{}/{}".format(p.get("owner"), p.get("id"))}
    except Exception:
        pass
    return None, None


def common_name_for(sci):
    try:
        con = db_connect()
        try:
            r = con.execute("SELECT Com_Name FROM detections WHERE Sci_Name = ? LIMIT 1", (sci,)).fetchone()
            return r[0] if r else None
        finally:
            con.close()
    except sqlite3.Error:
        return None


def get_image(sci):
    """Return path of the cached image for a species, downloading it if needed."""
    key = slug(sci)
    img_path = IMG_DIR / (key + ".jpg")
    meta_path = IMG_DIR / (key + ".json")
    if img_path.exists():
        return img_path
    with _lock_for(key):
        if img_path.exists():
            return img_path
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text())
                wait = IMAGE_ERROR_RETRY_SECONDS if meta.get("error") else IMAGE_RETRY_SECONDS
                if meta.get("missing") and time.time() - meta.get("checked", 0) < wait:
                    return None
            except ValueError:
                pass
        com = common_name_for(sci) or WINGSPAN_NAMES.get(_norm(sci))
        conf = read_birdnet_conf()
        provider = conf.get("IMAGE_PROVIDER", "").upper()
        fetchers = [lambda: fetch_wikipedia(sci, com), lambda: fetch_flickr(sci, com, conf.get("FLICKR_API_KEY"))]
        if provider == "FLICKR":
            fetchers.reverse()
        had_error = False
        for fetch in fetchers:
            try:
                with _fetch_guard:
                    srcs, meta = fetch()
                    data = None
                    for src in srcs or []:
                        try:
                            data = http_get(src, timeout=30)
                            break
                        except Exception:
                            had_error = True
            except FetchError:
                had_error = True
                continue
            if not data:
                continue
            tmp = img_path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(img_path)
            meta.update({"source": src, "checked": time.time()})
            meta_path.write_text(json.dumps(meta))
            return img_path
        meta_path.write_text(json.dumps({"missing": True, "error": had_error, "checked": time.time()}))
        return None


# ---------------------------------------------------------------- recordings

def recordings_dir():
    """Where BirdNET-Pi keeps its extracted clips: <EXTRACTED>/By_Date/<date>/<Common_Name>/<file>."""
    extracted = os.environ.get("BIRDPI_EXTRACTED") or read_birdnet_conf().get("EXTRACTED") or str(HOME / "BirdSongs/Extracted")
    extracted = extracted.replace("$HOME", str(HOME)).replace("${HOME}", str(HOME))
    return Path(extracted) / "By_Date"


def best_clip(sci):
    """The highest-confidence recording of a species that is still on disk.
    (BirdNET-Pi deletes old clips when the disk fills, so we check that the file exists.)"""
    base = recordings_dir()
    con = db_connect()
    try:
        rows = con.execute(
            "SELECT Date, Time, Com_Name, File_Name, Confidence FROM detections "
            "WHERE Sci_Name = ? AND Confidence >= ? ORDER BY Confidence DESC, Date DESC, Time DESC LIMIT 200",
            (sci, MIN_CONFIDENCE),
        ).fetchall()
    finally:
        con.close()
    for r in rows:
        folder = r["Com_Name"].replace("'", "").replace(" ", "_")
        rel = "{}/{}/{}".format(r["Date"], folder, r["File_Name"])
        if (base / rel).is_file():
            spectro = (base / (rel + ".png")).is_file()
            return {
                "audio": "/audio/" + urllib.parse.quote(rel),
                "spectrogram": "/audio/" + urllib.parse.quote(rel + ".png") if spectro else None,
                "confidence": round(float(r["Confidence"]) * 100),
                "date": r["Date"],
                "time": r["Time"],
            }
    return {}


def image_meta(sci):
    try:
        return json.loads((IMG_DIR / (slug(sci) + ".json")).read_text())
    except (OSError, ValueError):
        return {}


def prefetch_images():
    """Warm the image cache in the background so the wall loads quickly."""
    while True:
        try:
            con = db_connect()
            try:
                names = [r[0] for r in con.execute("SELECT DISTINCT Sci_Name FROM detections")]
            finally:
                con.close()
            # Then the Wingspan birds not heard yet, so the Wingspan tab has photos too.
            have = {_norm(n) for n in names}
            names += [c["sci"] for c in WINGSPAN_CARDS if _norm(c["sci"]) not in have]
            for sci in names:
                if (IMG_DIR / (slug(sci) + ".jpg")).exists():
                    continue
                get_image(sci)
                time.sleep(1)  # be polite to Wikipedia / Flickr
        except Exception as e:  # keep the thread alive no matter what
            print("prefetch error:", e, flush=True)
        time.sleep(15 * 60)


# ---------------------------------------------------------------- http

class Handler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive and proper byte ranges for audio on iPad Safari

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(STATIC_DIR), **kw)

    def log_message(self, fmt, *args):
        pass  # keep the journal quiet; errors are still printed

    def send_json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_recording(self, rel):
        """Serve a clip from BirdNET-Pi's recordings folder, with byte ranges (iPad Safari needs them)."""
        base = recordings_dir().resolve()
        try:
            f = (base / rel).resolve()
            f.relative_to(base)  # refuse anything outside the recordings folder
        except (ValueError, OSError):
            f = None
        ctype = AUDIO_TYPES.get(f.suffix.lower()) if f else None
        if not f or not ctype or not f.is_file():
            self.send_response(HTTPStatus.NOT_FOUND)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        size = f.stat().st_size
        start, end = 0, size - 1
        m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", ""))
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), size - 1)
            else:  # suffix range: last N bytes
                start = max(0, size - int(m.group(2)))
            if start > end:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", "bytes */{}".format(size))
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Range", "bytes {}-{}/{}".format(start, end, size))
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        with open(f, "rb") as fh:
            fh.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = fh.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        try:
            if path == "/api/species":
                rng = qs.get("range", ["today"])[0]
                if rng not in RANGES:
                    rng = "today"
                return self.send_json(species_summary(rng))
            if path == "/api/recent":
                return self.send_json(recent_detections(qs.get("since", [""])[0]))
            if path == "/api/wingspan":
                return self.send_json(wingspan_collection())
            if path == "/api/clip":
                return self.send_json(best_clip(qs.get("sci", [""])[0]))
            if path == "/api/clip-audio":
                # Redirect straight to the best clip, so the page can start playback during the tap itself.
                clip = best_clip(qs.get("sci", [""])[0])
                self.send_response(302 if clip else 404)
                if clip:
                    self.send_header("Location", clip["audio"])
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path.startswith("/audio/"):
                return self.send_recording(urllib.parse.unquote(path[len("/audio/"):]))
            if path == "/api/credits":
                sci = qs.get("sci", [""])[0]
                return self.send_json(image_meta(sci))
            if path.startswith("/img/"):
                sci = urllib.parse.unquote(path[len("/img/"):])
                img = get_image(sci) if sci else None
                if not img:
                    self.send_response(HTTPStatus.NOT_FOUND)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = img.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "public, max-age=604800")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
        except sqlite3.Error as e:
            return self.send_json({"error": "database: " + str(e)}, 503)
        if path in ("/", ""):
            self.path = "/index.html"
        return super().do_GET()


def main():
    print("BirdPi Wall: db={} port={} new_days={} rare<= {} days".format(DB_PATH, PORT, NEW_DAYS, RARE_MAX_DAYS), flush=True)
    threading.Thread(target=prefetch_images, daemon=True).start()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
