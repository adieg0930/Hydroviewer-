#!/usr/bin/env python3
"""Collect airport (ASOS) and DCP rain data for HydroViewer, one JSON file per NWS office.
DCP readings come from NOAA HADS (IEM if HADS fails); airport data and station locations come from IEM.
Runs on GitHub Actions. Standard library only."""
import csv, io, json, os, re, sys, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

CWAS = os.environ.get("CWAS", "PAH,MTR").replace(" ", "").upper().split(",")
IEM = "https://mesonet.agron.iastate.edu"
HADS = "https://hads.ncep.noaa.gov/nexhads2/servlet/DecodedData"
NOAA = "https://mapservices.weather.noaa.gov/static/rest/services/nws_reference_maps/nws_reference_map/MapServer"
OUT = "site/data"
LOOKBACK_HOURS = 27
_last = 0.0


def get(url, tries=3):
    """Fetch text, at least 2.5 s apart so IEM is not hammered."""
    global _last
    for attempt in range(tries):
        time.sleep(max(0.0, _last + 2.5 + attempt * 5 - time.time()))
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "HydroViewer-collector (GitHub Actions)"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read().decode("utf-8", "replace")
        except Exception as exc:
            error = exc
        finally:
            _last = time.time()
    raise RuntimeError(f"{error} for {url[:90]}")


def get_json(url):
    return json.loads(get(url))


def now_ms():
    return int(time.time() * 1000)


def stamp(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def in_ring(x, y, ring):
    inside = False
    for (x1, y1), (x2, y2) in zip((p[:2] for p in ring), (p[:2] for p in ring[1:] + ring[:1])):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def in_geometry(x, y, geom):
    polys = [geom["coordinates"]] if geom["type"] == "Polygon" else geom["coordinates"]
    return any(in_ring(x, y, p[0]) and not any(in_ring(x, y, h) for h in p[1:]) for p in polys)


def office_states(cwa):
    """States of an office, read from the office list in index.html."""
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html"), encoding="utf-8") as fh:
        found = re.search(r"cwa:\s*'%s'[^}]*?st:\s*'([A-Z,]+)'" % re.escape(cwa), fh.read())
    if not found:
        raise RuntimeError(f"no state list for {cwa}")
    return found.group(1).split(",")


def cwa_info(cwa):
    where = urllib.parse.quote(f"CWA='{cwa}'")
    shapes = get_json(f"{NOAA}/1/query?where={where}&outFields=CWA&outSR=4326&f=geojson")["features"]
    if not shapes:
        raise RuntimeError(f"no boundary for {cwa}")
    return [s["geometry"] for s in shapes], office_states(cwa)


def stations(states, kind, shapes, extra=""):
    out = []
    for st in states:
        for f in get_json(f"{IEM}/geojson/network.py?network={st}_{kind}{extra}")["features"]:
            lon, lat = f["geometry"]["coordinates"][:2]
            if any(in_geometry(lon, lat, g) for g in shapes):
                sid = str(f.get("id") or f["properties"].get("sid"))
                out.append({"id": sid, "name": f["properties"].get("sname") or sid, "lon": lon, "lat": lat})
    return out


def collect_currents(cwa):
    data = get_json(f"{IEM}/api/1/currents.json?wfo={cwa}")
    if not isinstance(data.get("data"), list):
        raise RuntimeError("unexpected currents reply")
    return {"data": data}


def collect_asos(sites):
    end = datetime.now(timezone.utc)
    q = [("data", "p01i"), ("tz", "Etc/UTC"), ("format", "onlycomma"), ("latlon", "yes"), ("report_type", "3"),
         ("trace", "0.0001"), ("missing", "M"), ("sts", stamp(end - timedelta(hours=LOOKBACK_HOURS))), ("ets", stamp(end))]
    q += [("station", s["id"]) for s in sites]
    text = get(f"{IEM}/cgi-bin/request/asos.py?{urllib.parse.urlencode(q)}")
    if "p01i" not in text[:500]:
        raise RuntimeError("unexpected ASOS reply")
    return {"csv": text}


def parse_hads(text, reports):
    rows = csv.reader(io.StringIO(text))
    head = next(rows, [])
    if head and "no results" in ",".join(head).lower():
        return
    if head[:2] != ["station", "utc_valid"]:
        raise RuntimeError("unexpected DCP reply")
    for row in rows:
        if len(row) < 3:
            continue
        t = datetime.strptime(row[1][:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        for key, value in zip(head[2:], row[2:]):
            if not key.startswith(("PCI", "PPH")) or value == "":
                continue
            try:
                number = float(value)
            except ValueError:
                continue
            if number >= 0:
                reports.setdefault(row[0], {}).setdefault(key, []).append([int(t.timestamp() * 1000), number])


def collect_dcp(sites):
    end = datetime.now(timezone.utc)
    reports = {}
    for i in range(0, len(sites), 25):
        q = {"stations": ",".join(s["id"] for s in sites[i:i + 25]), "sts": stamp(end - timedelta(hours=LOOKBACK_HOURS)),
             "ets": stamp(end + timedelta(minutes=5)), "what": "txt", "delim": "comma"}
        parse_hads(get(f"{IEM}/cgi-bin/request/hads.py?{urllib.parse.urlencode(q)}"), reports)
    return {"sites": sites, "reports": reports}


def parse_hads_decoded(text, wanted):
    """HADS pipe rows: nesdis|site|element|YYYY-MM-DD HH:MM|value|. Keeps PC, the running rain total."""
    oldest = now_ms() - LOOKBACK_HOURS * 3600000
    found = {}
    for line in text.splitlines():
        f = [x.strip() for x in line.split("|")]
        if len(f) < 5 or f[1] not in wanted or f[2] != "PC":
            continue
        try:
            t = int(datetime.strptime(f[3], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp() * 1000)
            value = float(f[4])
        except ValueError:
            continue
        if value >= 0 and t >= oldest:
            found.setdefault(f[1], {})[t] = value
    return {sid: {"PCIRGZZ": [[t, v] for t, v in sorted(rows.items())]} for sid, rows in found.items()}


def collect_dcp_hads(cwa, sites):
    """One request returns every DCP of an office."""
    q = {"sinceday": 1, "hsa": cwa, "state": "nil", "nesdis_ids": "nil", "of": 1}
    reports = parse_hads_decoded(get(f"{HADS}?{urllib.parse.urlencode(q)}"), {s["id"] for s in sites})
    if not reports:
        raise RuntimeError("no rain readings in the HADS reply")
    return {"source": "HADS", "sites": [s for s in sites if s["id"] in reports], "reports": reports}


def previous(cwa):
    """The file published by the last run, so one failed download does not blank the data."""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" not in repo:
        return {}
    owner, name = repo.split("/", 1)
    base = f"https://{owner.lower()}.github.io"
    if name.lower() != f"{owner.lower()}.github.io":
        base += f"/{name}"
    try:
        return json.loads(get(f"{base}/data/{cwa}.json?t={now_ms()}", tries=1))
    except Exception:
        return {}


def dcp(cwa, states, shapes, old):
    try:
        sites = stations(states, "DCP", shapes)
    except Exception as exc:
        if not old.get("sites"):
            raise
        print(f"::warning::{cwa} station list: {exc}; using the last one")
        sites = old["sites"]
    try:
        return collect_dcp_hads(cwa, sites)
    except Exception as exc:
        print(f"::warning::{cwa} HADS: {exc}; trying IEM")
        return {"source": "IEM", **collect_dcp(sites)}


FFG_URL = ("https://mapservices.weather.noaa.gov/raster/rest/services/precip/rfc_gridded_ffg/MapServer/export"
           "?bbox=-125,24,-66,50&bboxSR=4326&imageSR=4326&size=2360,1040&format=png32&transparent=true&f=image&layers=show:")


def site_base():
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" not in repo:
        return ""
    owner, name = repo.split("/", 1)
    base = f"https://{owner.lower()}.github.io"
    return base if name.lower() == f"{owner.lower()}.github.io" else f"{base}/{name}"


def get_bytes(url, timeout=45):
    req = urllib.request.Request(url, headers={"User-Agent": "HydroViewer-collector (GitHub Actions)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def is_picture(data):
    # a blank or error reply is tiny or not a PNG, and must not replace a good copy
    return data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) > 15000


def collect_ffg():
    """Lower-48 copies of RFC gridded flash flood guidance, used by the page when NOAA is down.
    Each deploy replaces the whole site, so the last good copy is carried forward."""
    base, times, noaa_up = site_base(), {}, True
    try:
        old = json.loads(get_bytes(f"{base}/data/ffg.json?t={now_ms()}", 20))
    except Exception:
        old = {}
    for layer in ("3", "7", "11", "15", "19"):
        data, at = None, old.get(layer)
        fresh = at and now_ms() - at < 30 * 60000
        if noaa_up and not fresh:
            try:
                got = get_bytes(FFG_URL + layer)
                if not is_picture(got):
                    raise RuntimeError(f"unusable reply, {len(got)} bytes")
                data, at = got, now_ms()
                print(f"FFG layer {layer}: OK, {len(got)} bytes")
            except Exception as exc:
                print(f"::warning::FFG layer {layer}: {exc}")
                noaa_up = False  # do not spend the job's time limit on a server that is down
        if data is None and at:
            try:
                got = get_bytes(f"{base}/data/ffg_{layer}.png?t={at}", 30)
                data = got if is_picture(got) else None
            except Exception as exc:
                print(f"::warning::FFG layer {layer}: last copy not readable: {exc}")
        if data:
            with open(f"{OUT}/ffg_{layer}.png", "wb") as fh:
                fh.write(data)
            times[layer] = at
    with open(f"{OUT}/ffg.json", "w") as fh:
        json.dump(times, fh)


def main():
    os.makedirs(OUT, exist_ok=True)
    collect_ffg()
    good = 0
    for cwa in CWAS:
        old, result = previous(cwa), {"cwa": cwa}
        try:
            shapes, states = cwa_info(cwa)
        except Exception as exc:
            print(f"::warning::{cwa}: {exc}")
            shapes, states = [], []
        parts = {
            "currents": lambda: collect_currents(cwa),
            "asos": lambda: collect_asos(stations(states, "ASOS", shapes)),
            "dcp": lambda: dcp(cwa, states, shapes, old.get("dcp", {})),
        }
        for part, job in parts.items():
            try:
                if part != "currents" and not shapes:
                    raise RuntimeError("no office boundary")
                started = now_ms()
                result[part] = {"at": started, **job()}
                good += 1
                extra = f" from {result[part]['source']}, {len(result[part]['reports'])} sites reporting" if part == "dcp" else ""
                print(f"{cwa} {part}: OK{extra}")
            except Exception as exc:
                print(f"::warning::{cwa} {part}: {exc}")
                if part in old:
                    result[part] = old[part]  # keeps its old time stamp
        with open(f"{OUT}/{cwa}.json", "w") as fh:
            json.dump(result, fh, separators=(",", ":"))
    if not good:
        sys.exit("Nothing could be downloaded; leaving the published site as it is.")


if __name__ == "__main__":
    main()
