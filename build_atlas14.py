#!/usr/bin/env python3
"""Turn NOAA Atlas 14 GIS grids into small map tiles the page can load.
Run once by GitHub Actions; the result is committed in atlas14/."""
import gzip, io, json, math, os, re, sys, time, urllib.request, zipfile
import numpy as np

BASE = "https://hdsc.nws.noaa.gov/pub/hdsc/data/"
VOLUMES = ["orb", "se", "mw", "ne", "tx", "sa", "sw", "inw", "hi", "pr", "ak"]
ARIS = [1, 2, 5, 10, 25, 50, 100, 200, 500, 1000]
DURS = ["15ma", "30ma", "60ma", "03ha", "06ha", "12ha", "24ha"]
CELL, SIZE, DEG = 0.025, 80, 2          # 2 x 2 degree tiles of 80 x 80 cells
tiles = {}                              # (lat, lon) -> uint16 [dur, ari, row, col], 0.01 inch


def get(url):
    for n in range(5):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "HydroViewer atlas14 builder"})
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except Exception as e:
            if n == 4:
                raise
            print("retry", url, e, flush=True)
            time.sleep(10 * (n + 1))


def read_grid(blob):
    z = zipfile.ZipFile(io.BytesIO(blob))
    name = max((i for i in z.infolist() if not i.filename.lower().endswith((".xml", ".prj", ".pdf"))),
               key=lambda i: i.file_size).filename   # the grid is .asc or .txt
    print("  reading", name, flush=True)
    f = io.TextIOWrapper(z.open(name), "ascii", errors="ignore")
    head = {}
    while True:
        line = f.readline().split()
        if len(line) == 2 and line[0][0].isalpha():
            head[line[0].lower()] = float(line[1])
        else:
            break
    body = " ".join(line) + " " + f.read()
    nc, nr, dx = int(head["ncols"]), int(head["nrows"]), head["cellsize"]
    a = np.fromstring(body, dtype=np.float32, sep=" ").reshape(nr, nc)
    a[(a == head.get("nodata_value", -9999)) | (a <= 0)] = 0
    x0 = head["xllcorner"] if "xllcorner" in head else head["xllcenter"] - dx / 2
    y0 = head["yllcorner"] if "yllcorner" in head else head["yllcenter"] - dx / 2
    return a, x0, y0 + nr * dx, dx      # west edge, north edge


def add(a, west, north, dx, d, k):
    nr, nc = a.shape
    south, east = north - nr * dx, west + nc * dx
    hundredths = np.minimum(np.rint(a / 10.0), 65535).astype(np.uint16)  # source is 0.001 inch
    off = (np.arange(SIZE) + 0.5) * CELL
    for la in range(math.floor(south / DEG), math.floor(north / DEG) + 1):
        for lo in range(math.floor(west / DEG), math.floor(east / DEG) + 1):
            row = np.floor((north - (la * DEG + off)) / dx).astype(int)
            col = np.floor((lo * DEG + off - west) / dx).astype(int)
            rok, cok = (row >= 0) & (row < nr), (col >= 0) & (col < nc)
            if not rok.any() or not cok.any():
                continue
            part = np.zeros((SIZE, SIZE), np.uint16)
            part[np.ix_(rok, cok)] = hundredths[np.ix_(row[rok], col[cok])]
            if not part.any():
                continue
            t = tiles.get((la, lo))
            if t is None:
                t = tiles[(la, lo)] = np.zeros((len(DURS), len(ARIS), SIZE, SIZE), np.uint16)
            cell = t[d, k]
            empty = cell == 0           # earlier volumes win where two overlap
            cell[empty] = part[empty]


for vol in VOLUMES:
    listing = get(BASE + vol + "/").decode("utf-8", "ignore")
    pat = re.compile(r'href="([a-z]+?(\d+)yr(%s)a?\.zip)"' % "|".join(x[:-1] for x in DURS))
    found = {}
    for name, ari, dur in pat.findall(listing):
        if int(ari) in ARIS:
            found[(DURS.index(dur + "a"), ARIS.index(int(ari)))] = name
    print(vol, len(found), "grids", flush=True)
    if len(found) < 40:
        sys.exit(f"{vol}: expected grids are missing")
    for (d, k), name in sorted(found.items()):
        add(*read_grid(get(f"{BASE}{vol}/{name}")), d, k)


def at(lat, lon, dur, ari):
    t = tiles[(math.floor(lat / DEG), math.floor(lon / DEG))]
    r = int((lat % DEG) / CELL)
    c = int((lon % DEG) / CELL)
    return t[DURS.index(dur), ARIS.index(ari), r, c] / 100.0


# stop if the numbers do not look like inches of rain
for label, lat, lon, lo, hi in [("Paducah", 37.07, -88.77, 5, 12), ("Miami", 25.80, -80.30, 9, 22),
                                ("Sacramento", 38.55, -121.45, 2.5, 8)]:
    v = at(lat, lon, "24ha", 100)
    print(f"{label} 100-year 24-hour: {v:.2f} in", flush=True)
    if not lo <= v <= hi:
        sys.exit(f"{label}: {v} is outside {lo}-{hi}")

os.makedirs("atlas14", exist_ok=True)
for (la, lo), t in tiles.items():
    with open(f"atlas14/t_{la}_{lo}.bin.gz", "wb") as f:
        f.write(gzip.compress(t.astype("<u2").tobytes(), 9, mtime=0))
json.dump({"cell": CELL, "size": SIZE, "deg": DEG, "aris": ARIS, "hours": [0.25, 0.5, 1, 3, 6, 12, 24],
           "tiles": sorted(f"{la}_{lo}" for la, lo in tiles)}, open("atlas14/index.json", "w"))
print(len(tiles), "tiles written")
