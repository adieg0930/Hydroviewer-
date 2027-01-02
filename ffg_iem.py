#!/usr/bin/env python3
"""Backup flash flood guidance from the Iowa State (IEM) archive of RFC 5 km GRIB2 files.
Writes small lat/lon pictures the page reads when NOAA's map server fails.
Pixel value: red*256 + green = guidance in hundredths of an inch; clear = no guidance."""
import json, struct, urllib.error, zlib
from datetime import datetime, timedelta, timezone

import numpy as np
import pygrib
from pyproj import Proj

from collect import OUT, get_bytes, now_ms, site_base

ARCHIVE = "https://mesonet.agron.iastate.edu/archive/data"
XMIN, XMAX, YMIN, YMAX, STEP = -125.0, -66.0, 24.0, 50.0, 0.05
LAYERS = {1: "3", 3: "7", 6: "11", 12: "15"}  # hours -> the page's layer number


def png(cents):
    h, w = cents.shape
    rgba = np.zeros((h, w, 4), np.uint8)
    rgba[..., 0], rgba[..., 1] = cents >> 8, cents & 255
    rgba[..., 3] = np.where(cents > 0, 255, 0)
    raw = b"".join(b"\0" + row.tobytes() for row in rgba)
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def regrid(values, lats, lons, projparams):
    """Nearest 5 km cell for every point of the lat/lon picture. values are millimetres."""
    proj = Proj(projparams)
    gx, gy = proj(lons[:2, :2], lats[:2, :2])
    dx, dy = gx[0, 1] - gx[0, 0], gy[1, 0] - gy[0, 0]
    tlon = np.arange(XMIN + STEP / 2, XMAX, STEP)
    tlat = np.arange(YMAX - STEP / 2, YMIN, -STEP)
    x, y = proj(*np.meshgrid(tlon, tlat))
    i = np.rint((x - gx[0, 0]) / dx).astype(int)
    j = np.rint((y - gy[0, 0]) / dy).astype(int)
    inside = (i >= 0) & (i < values.shape[1]) & (j >= 0) & (j < values.shape[0])
    filled = np.ma.filled(values.astype(float), 0.0)
    out = np.zeros(x.shape)
    out[inside] = filled[j[inside], i[inside]]
    inches = np.where((out > 0) & (out < 1000), out / 25.4, 0)
    return np.rint(inches * 100).astype(np.uint16)


def convert(path):
    pictures = {}
    for m in pygrib.open(path):
        hours = int(m.stepRange.split("-")[-1])
        if m.shortName != "ffldg" or hours not in LAYERS or m.units != "kg m**-2":
            continue
        lats, lons = m.latlons()
        cents = regrid(m.values, lats, (lons + 180) % 360 - 180, m.projparams)
        if cents.any():
            pictures[LAYERS[hours]] = png(cents)
    return pictures


def newest(after):
    """(issued ms, file bytes) of the newest file issued after `after`, else None."""
    now = datetime.now(timezone.utc)
    slot = now.replace(hour=now.hour // 6 * 6, minute=0, second=0, microsecond=0)
    for back in range(4):
        d = slot - timedelta(hours=6 * back)
        issued = int(d.timestamp() * 1000)
        if issued <= after:
            return None
        try:
            return issued, get_bytes(f"{ARCHIVE}/{d:%Y/%m/%d}/model/ffg/5kmffg_{d:%Y%m%d%H}.grib2", 60)
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
    return None


def main():
    base = site_base()
    try:
        old = json.loads(get_bytes(f"{base}/data/ffg_iem.json?t={now_ms()}", 20))
        kept = {k: get_bytes(f"{base}/data/ffg_iem_{k}.png?t={old['issued']}", 30) for k in old["layers"]}
    except Exception:
        old, kept = {"issued": 0}, {}
    issued, pictures = old["issued"], kept
    try:
        found = newest(issued)
        if found:
            with open("ffg.grib2", "wb") as fh:
                fh.write(found[1])
            fresh = convert("ffg.grib2")
            if not {"3", "7", "11"} <= fresh.keys():
                raise RuntimeError(f"file is missing durations, only {sorted(fresh)}")
            issued, pictures = found[0], fresh
    except Exception as exc:
        print(f"::warning::IEM FFG: {exc}")
    for k, data in pictures.items():
        with open(f"{OUT}/ffg_iem_{k}.png", "wb") as fh:
            fh.write(data)
    if pictures:
        with open(f"{OUT}/ffg_iem.json", "w") as fh:
            json.dump({"issued": issued, "layers": sorted(pictures)}, fh)
        print(f"IEM FFG: issued {datetime.fromtimestamp(issued / 1000, timezone.utc):%Y-%m-%d %HZ}, layers {sorted(pictures)}")


if __name__ == "__main__":
    main()
