"""Hyderabad specific verification using official Telangana TGRAC HMDA, ORR, and GHMC GIS layers."""
import json
import math
import os
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from logic import verdict_for

TGRAC_BASE = "https://www.tgrac.telangana.gov.in/arcgis/rest/services/TIS_Folder/HMDA_ORR_GHMC_Water_Bodies/MapServer"
HMDA_BBOX = (16.85, 77.90, 17.95, 79.15)  # lat_min, lon_min, lat_max, lon_max

_cache_lock = threading.Lock()
_cache = {}
CACHE_TTL = 3600


def in_hyderabad_bbox(lat: float, lon: float) -> bool:
    return HMDA_BBOX[0] <= lat <= HMDA_BBOX[2] and HMDA_BBOX[1] <= lon <= HMDA_BBOX[3]


def _query_layer(layer_id: int, params: dict, timeout: float = 7.0) -> dict:
    q = dict(params)
    q["f"] = "json"
    url = f"{TGRAC_BASE}/{layer_id}/query?{urllib.parse.urlencode(q)}"
    req = urllib.request.Request(url, headers={"User-Agent": "LandScan/2.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


# ---------- planar geometry in meters around plot center ----------

def _proj_fn(lat0: float, lon0: float):
    kx = 111320.0 * math.cos(math.radians(lat0))
    ky = 110540.0
    return lambda lon, lat: ((lon - lon0) * kx, (lat - lat0) * ky)


def _plot_ring_xy(spec: dict, proj) -> list:
    if spec.get("polygon"):
        return [proj(p[0], p[1]) for p in spec["polygon"]]
    lat0, lon0 = spec["lat"], spec["lon"]
    r = float(spec.get("radius") or 100.0)
    cx, cy = proj(lon0, lat0)
    pts = []
    for i in range(25):
        ang = 2.0 * math.pi * (i % 24) / 24.0
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return pts


def _point_in_ring(pt, ring) -> bool:
    x, y = pt
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _point_seg_dist(p, a, b) -> float:
    px, py = p
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    if denom <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / denom))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _seg_intersects(a1, a2, b1, b2) -> bool:
    def ccw(p1, p2, p3):
        return (p3[1] - p1[1]) * (p2[0] - p1[0]) > (p2[1] - p1[1]) * (p3[0] - p1[0])
    return ccw(a1, b1, b2) != ccw(a2, b1, b2) and ccw(a1, a2, b1) != ccw(a1, a2, b2)


def _poly_dist_m(plot_xy: list, target_rings: list, proj) -> float:
    best = float("inf")
    for raw_ring in target_rings:
        if len(raw_ring) < 3:
            continue
        ring = [proj(pt[0], pt[1]) for pt in raw_ring]
        if any(_point_in_ring(p, ring) for p in plot_xy):
            return 0.0
        if any(_point_in_ring(p, plot_xy) for p in ring):
            return 0.0
        for i in range(len(plot_xy) - 1):
            a1, a2 = plot_xy[i], plot_xy[i + 1]
            for j in range(len(ring) - 1):
                b1, b2 = ring[j], ring[j + 1]
                if _seg_intersects(a1, a2, b1, b2):
                    return 0.0
                best = min(
                    best,
                    _point_seg_dist(a1, b1, b2),
                    _point_seg_dist(a2, b1, b2),
                    _point_seg_dist(b1, a1, a2),
                    _point_seg_dist(b2, a1, a2),
                )
    return best


def _line_dist_m(plot_xy: list, target_paths: list, proj) -> float:
    best = float("inf")
    for raw_path in target_paths:
        if len(raw_path) < 2:
            continue
        path = [proj(pt[0], pt[1]) for pt in raw_path]
        if any(_point_in_ring(p, plot_xy) for p in path):
            return 0.0
        for i in range(len(plot_xy) - 1):
            a1, a2 = plot_xy[i], plot_xy[i + 1]
            for j in range(len(path) - 1):
                b1, b2 = path[j], path[j + 1]
                if _seg_intersects(a1, a2, b1, b2):
                    return 0.0
                best = min(
                    best,
                    _point_seg_dist(a1, b1, b2),
                    _point_seg_dist(a2, b1, b2),
                    _point_seg_dist(b1, a1, a2),
                    _point_seg_dist(b2, a1, a2),
                )
    return best


def _decimate_coords(coords: list, limit: int = 120) -> list:
    if len(coords) <= limit:
        return [[round(p[0], 6), round(p[1], 6)] for p in coords]
    step = max(1, len(coords) // limit)
    out = [[round(coords[i][0], 6), round(coords[i][1], 6)] for i in range(0, len(coords), step)]
    if out[-1] != [round(coords[-1][0], 6), round(coords[-1][1], 6)]:
        out.append([round(coords[-1][0], 6), round(coords[-1][1], 6)])
    return out


def _plot_envelope(spec: dict, pad_m: float = 400.0) -> str:
    lat0, lon0 = spec["lat"], spec["lon"]
    if spec.get("polygon"):
        lons = [p[0] for p in spec["polygon"]]
        lats = [p[1] for p in spec["polygon"]]
        lon_min, lon_max = min(lons), max(lons)
        lat_min, lat_max = min(lats), max(lats)
    else:
        r = float(spec.get("radius") or 100.0)
        dlat = r / 110540.0
        dlon = r / (111320.0 * max(0.2, math.cos(math.radians(lat0))))
        lat_min, lat_max = lat0 - dlat, lat0 + dlat
        lon_min, lon_max = lon0 - dlon, lon0 + dlon
    pad_lat = pad_m / 110540.0
    pad_lon = pad_m / (111320.0 * max(0.2, math.cos(math.radians(lat0))))
    return f"{lon_min - pad_lon:.6f},{lat_min - pad_lat:.6f},{lon_max + pad_lon:.6f},{lat_max + pad_lat:.6f}"


def _clean_status(val: str) -> str:
    s = " ".join(str(val or "").split()).strip()
    return s or "Recorded water body"


# ---------- main lookup ----------

def check(spec: dict):
    """Return Hyderabad HMDA and TGRAC spatial verification summary or None if outside region."""
    lat, lon = float(spec["lat"]), float(spec["lon"])
    if not in_hyderabad_bbox(lat, lon):
        return None

    if os.environ.get("LANDSCAN_DEMO_MODE", "").strip().lower() in ("1", "true", "yes"):
        return {
            "in_hmda": True,
            "available": False,
            "jurisdiction": "Hyderabad HMDA region",
            "village": None,
            "mandal": None,
            "lakes": [],
            "disappeared": [],
            "streams": [],
            "note": "TGRAC live lookup skipped in sample mode.",
        }

    cache_key = json.dumps(
        {
            "lat": round(lat, 4),
            "lon": round(lon, 4),
            "r": round(float(spec.get("radius") or 0), 0),
            "p": len(spec.get("polygon") or []),
        },
        sort_keys=True,
    )
    now = time.time()
    with _cache_lock:
        hit = _cache.get(cache_key)
        if hit and now - hit[0] < CACHE_TTL:
            return hit[1]

    pt_geom = f"{lon:.6f},{lat:.6f}"
    env_400 = _plot_envelope(spec, 400.0)
    env_200 = _plot_envelope(spec, 200.0)

    def q_boundary():
        return _query_layer(6, {
            "geometry": pt_geom, "geometryType": "esriGeometryPoint", "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects", "outFields": "Admin", "returnGeometry": "false",
        })

    def q_village():
        return _query_layer(9, {
            "geometry": pt_geom, "geometryType": "esriGeometryPoint", "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects", "outFields": "V_Name,Mandal_Nam,Admin", "returnGeometry": "false",
        })

    def q_lakes():
        return _query_layer(13, {
            "geometry": env_400, "geometryType": "esriGeometryEnvelope", "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": "WB_Name,Area,Area_Total,WBS_2023,WBS_2011,Admin,Village,Mandal,District,WB_Type",
            "returnGeometry": "true", "outSR": "4326",
        })

    def q_disappeared():
        return _query_layer(16, {
            "geometry": env_200, "geometryType": "esriGeometryEnvelope", "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": "TYPE,AREA_Ha,Area_Ac",
            "returnGeometry": "true", "outSR": "4326",
        })

    def q_streams():
        return _query_layer(22, {
            "geometry": env_200, "geometryType": "esriGeometryEnvelope", "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": "Categories,Order_,Basin",
            "returnGeometry": "true", "outSR": "4326",
        })

    try:
        with ThreadPoolExecutor(max_workers=5) as ex:
            f_bnd = ex.submit(q_boundary)
            f_vil = ex.submit(q_village)
            f_lak = ex.submit(q_lakes)
            f_dis = ex.submit(q_disappeared)
            f_str = ex.submit(q_streams)

            bnd_res = f_bnd.result()
            vil_res = f_vil.result()
            lak_res = f_lak.result()
            dis_res = f_dis.result()
            str_res = f_str.result()
    except Exception:
        return {
            "in_hmda": True,
            "available": False,
            "jurisdiction": "Hyderabad region",
            "village": None,
            "mandal": None,
            "lakes": [],
            "disappeared": [],
            "streams": [],
            "note": "Telangana TGRAC GIS server did not respond in time. Showing global satellite layers only.",
        }

    bnd_feats = bnd_res.get("features") or []
    vil_feats = vil_res.get("features") or []
    jurisdiction = (bnd_feats[0]["attributes"].get("Admin") if bnd_feats else None)
    village = (vil_feats[0]["attributes"].get("V_Name") if vil_feats else None)
    mandal = (vil_feats[0]["attributes"].get("Mandal_Nam") if vil_feats else None)
    if not jurisdiction and vil_feats:
        jurisdiction = vil_feats[0]["attributes"].get("Admin")

    if not bnd_feats and not vil_feats and not (lak_res.get("features") or []):
        res = {
            "in_hmda": False,
            "available": True,
            "jurisdiction": None,
            "village": None,
            "mandal": None,
            "lakes": [],
            "disappeared": [],
            "streams": [],
            "note": None,
        }
        with _cache_lock:
            _cache[cache_key] = (now, res)
        return res

    proj = _proj_fn(lat, lon)
    plot_xy = _plot_ring_xy(spec, proj)

    lakes = []
    for f in (lak_res.get("features") or []):
        a = f.get("attributes") or {}
        rings = (f.get("geometry") or {}).get("rings") or []
        dist_m = _poly_dist_m(plot_xy, rings, proj)
        if dist_m > 350.0:
            continue
        try:
            area_m2 = float(a.get("Area") or 0)
        except (TypeError, ValueError):
            area_m2 = 0.0
        area_ac = float(a.get("Area_Total") or 0)
        area_ha = (area_m2 / 10000.0) if area_m2 > 0 else (area_ac * 0.404686)
        buffer_m = 30 if area_ha >= 10.0 else 9
        name = " ".join(str(a.get("WB_Name") or "Unnamed water body").split()).strip()
        lakes.append({
            "name": name,
            "dist_m": round(dist_m, 1),
            "buffer_m": buffer_m,
            "area_acres": round(area_ac, 2),
            "area_ha": round(area_ha, 2),
            "status_2023": _clean_status(a.get("WBS_2023")),
            "status_2011": _clean_status(a.get("WBS_2011")),
            "village": a.get("Village") or village,
            "mandal": a.get("Mandal") or mandal,
            "type": a.get("WB_Type") or "Tank",
            "rings": [_decimate_coords(r) for r in rings[:3]],
        })
    lakes.sort(key=lambda x: x["dist_m"])
    lakes = lakes[:5]

    disappeared = []
    for f in (dis_res.get("features") or []):
        a = f.get("attributes") or {}
        rings = (f.get("geometry") or {}).get("rings") or []
        dist_m = _poly_dist_m(plot_xy, rings, proj)
        if dist_m > 150.0:
            continue
        disappeared.append({
            "dist_m": round(dist_m, 1),
            "area_acres": round(float(a.get("Area_Ac") or 0), 2),
            "area_ha": round(float(a.get("AREA_Ha") or 0), 2),
            "type": a.get("TYPE") or "Tank",
            "rings": [_decimate_coords(r) for r in rings[:2]],
        })
    disappeared.sort(key=lambda x: x["dist_m"])
    disappeared = disappeared[:4]

    streams = []
    for f in (str_res.get("features") or []):
        a = f.get("attributes") or {}
        paths = (f.get("geometry") or {}).get("paths") or []
        dist_m = _line_dist_m(plot_xy, paths, proj)
        if dist_m > 120.0:
            continue
        streams.append({
            "dist_m": round(dist_m, 1),
            "category": a.get("Categories") or "Drainage stream",
            "order": str(a.get("Order_") or ""),
            "basin": a.get("Basin") or "",
            "paths": [_decimate_coords(p, 80) for p in paths[:2]],
        })
    streams.sort(key=lambda x: x["dist_m"])
    streams = streams[:4]

    res = {
        "in_hmda": True,
        "available": True,
        "jurisdiction": jurisdiction or "HMDA region",
        "village": village,
        "mandal": mandal,
        "lakes": lakes,
        "disappeared": disappeared,
        "streams": streams,
        "note": None,
    }
    with _cache_lock:
        _cache[cache_key] = (now, res)
    return res


def apply(report: dict, hyd):
    """Merge Hyderabad TGRAC findings into the report flags and risk score."""
    report["hyderabad"] = hyd
    if not hyd or not hyd.get("in_hmda"):
        return report
    if not hyd.get("available"):
        if hyd.get("note"):
            report["flags"].append({
                "level": "info",
                "title": "Hyderabad water record",
                "detail": hyd["note"],
            })
        return report

    lakes = hyd.get("lakes") or []
    disappeared = hyd.get("disappeared") or []
    streams = hyd.get("streams") or []

    if lakes:
        top = lakes[0]
        dist = top["dist_m"]
        buf = top["buffer_m"]
        rule_text = f"Under Telangana rules, lakes of {top['area_ha']:.1f} ha carry a {buf} m buffer zone."
        if dist == 0:
            report["flags"].insert(0, {
                "level": "high",
                "title": f"Inside official HMDA water body: {top['name']}",
                "detail": f"TGRAC map records place this plot inside {top['name']}, {top['area_acres']:.1f} acres, marked as {top['status_2023'].lower()}. {rule_text}",
            })
            report["risk"] = min(100, report["risk"] + 40)
        elif dist <= buf:
            report["flags"].insert(0, {
                "level": "high",
                "title": f"Inside {buf} m buffer of {top['name']}",
                "detail": f"Plot sits {dist:.0f} m from the official TGRAC boundary of {top['name']}. {rule_text}",
            })
            report["risk"] = min(100, report["risk"] + 35)
        elif dist <= 120:
            report["flags"].append({
                "level": "medium",
                "title": f"Near official HMDA water body: {top['name']}",
                "detail": f"Plot sits {dist:.0f} m from {top['name']}, marked as {top['status_2023'].lower()}. Confirm official FTL pillars on site.",
            })
            report["risk"] = min(100, report["risk"] + 15)

    if disappeared:
        d0 = disappeared[0]
        if d0["dist_m"] == 0:
            report["flags"].insert(0, {
                "level": "high",
                "title": "Overlaps historical disappeared tank record",
                "detail": f"TGRAC historical layer shows a {d0['area_acres']:.1f} acre vanished water body overlapping this location. High HYDRAA scrutiny risk.",
            })
            report["risk"] = min(100, report["risk"] + 35)
        elif d0["dist_m"] <= 30:
            report["flags"].append({
                "level": "medium",
                "title": "Within 30 m of historical disappeared tank",
                "detail": f"TGRAC historical record shows a vanished {d0['area_acres']:.1f} acre tank {d0['dist_m']:.0f} m away.",
            })
            report["risk"] = min(100, report["risk"] + 15)

    if streams:
        s0 = streams[0]
        if s0["dist_m"] <= 15:
            report["flags"].append({
                "level": "medium",
                "title": f"Drainage stream or nala within {s0['dist_m']:.0f} m",
                "detail": "TGRAC drainage map shows a stream line near this boundary. Check local nala buffer width.",
            })
            report["risk"] = min(100, report["risk"] + 15)

    report["verdict"] = verdict_for(report["risk"])
    return report
