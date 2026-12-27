#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import argparse
import json
import math
import os
import re
import time
import warnings
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup

warnings.filterwarnings("ignore")

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36"

EUROPE = {
    "SK": (47.7, 16.8, 49.62, 22.6), "CZ": (48.55, 12.09, 51.06, 18.86),
    "AT": (46.37, 9.53, 49.02, 17.16), "DE": (47.27, 5.87, 55.06, 15.04),
    "PL": (49.0, 14.12, 54.84, 24.15), "HU": (45.73, 16.11, 48.59, 22.9),
    "SI": (45.42, 13.38, 46.88, 16.61), "HR": (42.39, 13.49, 46.55, 19.45),
    "IT": (35.49, 6.62, 47.09, 18.52), "FR": (41.33, -5.14, 51.09, 9.56),
    "ES": (35.99, -9.3, 43.79, 4.33), "PT": (36.96, -9.5, 42.15, -6.19),
    "BE": (49.5, 2.55, 51.51, 6.41), "NL": (50.75, 3.36, 53.63, 7.23),
    "LU": (49.44, 5.73, 50.18, 6.53), "DK": (54.56, 8.07, 57.75, 15.16),
    "SE": (55.34, 10.96, 69.06, 24.16), "NO": (57.98, 4.58, 71.19, 31.45),
    "FI": (59.81, 20.55, 70.09, 31.59), "EE": (57.51, 21.76, 59.68, 28.21),
    "LV": (55.67, 20.97, 58.09, 28.24), "LT": (53.9, 20.94, 56.45, 26.84),
    "IE": (51.42, -10.48, 55.39, -5.99), "GB": (49.96, -8.65, 60.86, 1.77),
    "CH": (45.82, 5.96, 47.81, 10.49), "RO": (43.62, 20.26, 48.27, 29.72),
    "BG": (41.23, 22.36, 44.21, 28.61), "GR": (34.8, 19.37, 41.75, 29.65),
    "RS": (42.23, 18.84, 46.19, 23.01), "TR": (35.81, 25.66, 42.11, 44.82),
}

PROXYABLE_STATES = {"AVAILABLE", "PARTIAL", "FULL", "OUT_OF_ORDER"}


def resolve_providers_dir(ev_map):
    cand = os.path.join(ev_map, "providers")
    if os.path.isdir(cand):
        return cand
    if os.path.isdir(ev_map):
        return ev_map
    raise FileNotFoundError(f"Cannot find providers directory inside '{ev_map}'")


def load_ev_map(ev_map):
    providers = {}
    pdir = resolve_providers_dir(ev_map)
    for pid in sorted(os.listdir(pdir)):
        full_pid_dir = os.path.join(pdir, pid)
        if not os.path.isdir(full_pid_dir):
            continue
        fp = os.path.join(full_pid_dir, "latest", "connectors_unified.json")
        if not os.path.exists(fp):
            continue
        with open(fp, encoding="utf-8") as fh:
            rows = json.load(fh)
        by_sid = {}
        for r in rows:
            sid = r.get("station_id")
            if sid is None:
                continue
            sid = str(sid)
            st = by_sid.setdefault(
                sid,
                {
                    "station_id": sid,
                    "lat": r.get("lat"),
                    "lon": r.get("lon"),
                    "country": r.get("country"),
                    "connectors": [],
                },
            )
            st["connectors"].append(
                {
                    "connector_id": str(r.get("connector_id")),
                    "status": str(r.get("status") or "UNKNOWN").upper(),
                }
            )
        providers[pid] = by_sid
    return providers


def daily_status(st, pid):
    statuses = [c["status"] for c in st["connectors"]]
    total = len(statuses)
    if total == 0:
        return {"s": "UNKNOWN", "a": None, "t": 0, "src": "unknown"}
    if pid == "eon":
        ins = sum(1 for s in statuses if s in ("IN-SERVICE", "IN_SERVICE", "INSERVICE"))
        if ins == total:
            return {"s": "OPERATIONAL", "a": None, "t": total, "src": "admin"}
        if ins == 0:
            return {"s": "OUT_OF_ORDER", "a": 0, "t": total, "src": "admin"}
        return {"s": "PARTIAL", "a": None, "t": total, "src": "admin"}
    if pid == "ionity":
        act = sum(1 for s in statuses if s in ("ACTIVE", "OPEN", "AVAILABLE"))
        pl = sum(1 for s in statuses if s in ("PLANNED", "PLAN"))
        if act == total:
            return {"s": "OPERATIONAL", "a": None, "t": total, "src": "network"}
        if pl == total:
            return {"s": "PLANNED", "a": None, "t": total, "src": "network"}
        if act > 0:
            return {"s": "PARTIAL", "a": None, "t": total, "src": "network"}
        return {"s": "UNKNOWN", "a": None, "t": total, "src": "network"}
    if pid == "tesla":
        op = sum(1 for s in statuses if s in ("OPEN", "ACTIVE"))
        cl = sum(1 for s in statuses if s in ("CLOSED", "CLOSE"))
        pl = sum(1 for s in statuses if s in ("PLAN", "PLANNED"))
        if op == total:
            return {"s": "OPERATIONAL", "a": None, "t": total, "src": "network"}
        if cl == total:
            return {"s": "CLOSED", "a": None, "t": total, "src": "network"}
        if pl == total:
            return {"s": "PLANNED", "a": None, "t": total, "src": "network"}
        if op > 0:
            return {"s": "PARTIAL", "a": None, "t": total, "src": "network"}
        return {"s": "UNKNOWN", "a": None, "t": total, "src": "network"}
    return {"s": "UNKNOWN", "a": None, "t": total, "src": "unknown"}


def status_from_counts(total, avail, charging=0, out=0):
    if total is None or total <= 0:
        return "UNKNOWN"
    if avail is None:
        return "UNKNOWN"
    if avail >= total:
        return "AVAILABLE"
    if avail > 0:
        return "PARTIAL"
    if charging > 0 and out == 0:
        return "FULL"
    if out > 0:
        return "OUT_OF_ORDER"
    return "FULL"


def fetch_zse():
    url = "https://zsedrive.sk/api/web/v1/stations"
    params = {
        "gpsNorthWestLat": 49.62,
        "gpsNorthWestLon": 16.8,
        "gpsSouthEastLat": 47.7,
        "gpsSouthEastLon": 22.6,
        "limit": 5000,
    }
    r = requests.get(
        url,
        params=params,
        headers={
            "User-Agent": UA,
            "Accept": "application/json",
            "Referer": "https://zsedrive.sk/mapa",
        },
        timeout=30,
        verify=False,
    )
    r.raise_for_status()
    out = {}
    for it in (r.json().get("list") or []):
        sid = str(it.get("id"))
        total = it.get("connectors")
        free = it.get("freeConnectors")
        if total is None or total <= 0 or free is None:
            st = "UNKNOWN"
        elif free >= total:
            st = "AVAILABLE"
        elif free > 0:
            st = "PARTIAL"
        else:
            st = "FULL"
        out[sid] = {"s": st, "a": free if total else None, "t": total or None, "src": "live"}
    return out


def fetch_agevolt():
    url = "https://api.my.agevolt.com/oicp/ocpi/public/cpo/2.2.1/locations"
    out = {}
    pages = 0
    while url and pages < 50:
        r = requests.get(
            url,
            headers={"User-Agent": UA, "Accept": "application/json"},
            timeout=30,
            verify=False,
        )
        if r.status_code != 200:
            break
        j = r.json()
        data = j.get("data") if isinstance(j, dict) else j
        if isinstance(data, list):
            for loc in data:
                sid = str(loc.get("id"))
                evses = loc.get("evses") or []
                total = avail = charging = outn = 0
                cmap = {}
                for e in evses:
                    es = str(e.get("status") or "").upper()
                    conns = e.get("connectors") or []
                    n = len(conns)
                    total += n
                    if es == "AVAILABLE":
                        avail += n
                    elif es == "CHARGING":
                        charging += n
                    elif es in ("INOPERATIVE", "OUTOFORDER", "OUT_OF_ORDER", "BLOCKED"):
                        outn += n
                    for c in conns:
                        cid = str(c.get("id"))
                        if es == "AVAILABLE":
                            cmap[cid] = "AVAILABLE"
                        elif es == "CHARGING":
                            cmap[cid] = "CHARGING"
                        elif es in ("INOPERATIVE", "OUTOFORDER", "OUT_OF_ORDER", "BLOCKED"):
                            cmap[cid] = "OUT_OF_ORDER"
                        else:
                            cmap[cid] = es or "UNKNOWN"
                st = status_from_counts(total, avail, charging, outn)
                out[sid] = {"s": st, "a": avail, "t": total, "src": "live", "c": cmap}
        link = r.headers.get("Link") or r.headers.get("link") or ""
        nxt = None
        for part in link.split(","):
            m = re.search(r'<([^>]+)>\s*;\s*rel="next"', part)
            if m:
                nxt = m.group(1).strip()
                break
        url = nxt
        pages += 1
        time.sleep(0.05)
    return out


def tile_bbox(sw_lat, sw_lng, ne_lat, ne_lng, rows, cols):
    out = []
    la = (ne_lat - sw_lat) / rows
    lo = (ne_lng - sw_lng) / cols
    for r in range(rows):
        for c in range(cols):
            out.append(
                (sw_lat + r * la, sw_lng + c * lo, sw_lat + (r + 1) * la, sw_lng + (c + 1) * lo)
            )
    return out


def fetch_greenway():
    base = "https://api.greenway.sk"
    ops = "greenway,gw_partners,omv,zse,lidl,kaufland,ionity,orlen,pre,cez,se"
    out = {}

    def one(sw_lat, sw_lng, ne_lat, ne_lng, depth=0):
        if depth > 2:
            return
        params = {
            "max_power[from]": 0,
            "max_power[to]": 400,
            "operator": ops,
            "c_goodprices": 0,
            "ehdv": 0,
            "bbox": f"{sw_lng},{sw_lat},{ne_lng},{ne_lat}",
            "zoom": 15,
        }
        r = requests.get(
            f"{base}/api/map/clusters",
            params=params,
            headers={"User-Agent": UA, "Accept": "application/json"},
            timeout=20,
            verify=False,
        )
        if r.status_code != 200:
            return
        items = r.json().get("items") or []
        clusters = [x for x in items if x.get("kind") == "cluster"]
        for x in items:
            if x.get("kind") != "location":
                continue
            lid = str(x.get("id"))
            total = x.get("total")
            avail = x.get("available")
            av = str(x.get("availability") or "").lower()
            if "out" in av:
                st = "OUT_OF_ORDER"
            elif total and avail is not None and avail >= total:
                st = "AVAILABLE"
            elif avail and avail > 0:
                st = "PARTIAL"
            elif "occupied" in av or (total and avail == 0):
                st = "FULL"
            else:
                st = "UNKNOWN"
            out[lid] = {"s": st, "a": avail, "t": total, "src": "live"}
        if clusters and depth < 2:
            mlat = (sw_lat + ne_lat) / 2
            mlng = (sw_lng + ne_lng) / 2
            for q in [
                (sw_lat, sw_lng, mlat, mlng),
                (sw_lat, mlng, mlat, ne_lng),
                (mlat, sw_lng, ne_lat, mlng),
                (mlat, mlng, ne_lat, ne_lng),
            ]:
                one(*q, depth=depth + 1)
                time.sleep(0.03)

    for t in tile_bbox(47.7, 16.8, 49.62, 22.6, 6, 10):
        one(*t)
        time.sleep(0.03)
    return out


def fetch_mol():
    url = "https://account.molplugee.eu/stationFacade/findStationsInBounds"
    headers = {
        "User-Agent": UA,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Origin": "https://molplugee.hu",
        "Referer": "https://molplugee.hu/",
    }
    bbox = {
        "northEastLat": 55.0,
        "northEastLng": 30.0,
        "southWestLat": 42.0,
        "southWestLng": 10.0,
        "zoom": 6,
    }
    r = requests.post(url, json=bbox, headers=headers, timeout=30, verify=False)
    r.raise_for_status()
    out = {}
    for st in (r.json().get("data") or []):
        sid = str(st.get("id"))
        sockets = st.get("stationSockets") or []
        total = len(sockets)
        avail = sum(1 for s in sockets if not s.get("blocked"))
        ss = str(st.get("stationStatusId") or "").upper()
        if ss == "AVAILABLE":
            if total == 0:
                status, avail, total = "UNKNOWN", None, None
            elif avail >= total:
                status = "AVAILABLE"
            elif avail > 0:
                status = "PARTIAL"
            else:
                status = "FULL"
        elif ss in ("CHARGING", "OCCUPIED"):
            status, avail = "FULL", 0
        elif ss in ("OUT_OF_ORDER", "FAULTED", "INOPERATIVE"):
            status, avail = "OUT_OF_ORDER", 0
        else:
            status = "UNKNOWN"
        out[sid] = {"s": status, "a": avail, "t": total, "src": "live"}
    return out


def shell_status(s):
    if not s:
        return "UNKNOWN"
    t = str(s).lower()
    if "out" in t:
        return "OUT_OF_ORDER"
    if "occupied" in t or "charging" in t or "full" in t:
        return "FULL"
    if "available" in t:
        return "AVAILABLE"
    return "UNKNOWN"


def fetch_shell():
    base = "https://shellretaillocator.geoapp.me/api/v2/locations/within_bounds"
    out = {}
    q = deque(
        (sw_lat, sw_lng, ne_lat, ne_lng, 0)
        for sw_lat, sw_lng, ne_lat, ne_lng in EUROPE.values()
    )
    queries = 0
    max_queries = 800

    def ask(item):
        sw_lat, sw_lng, ne_lat, ne_lng, depth = item
        params = [
            ("sw[]", sw_lat),
            ("sw[]", sw_lng),
            ("ne[]", ne_lat),
            ("ne[]", ne_lng),
            ("with_all[fuels][]", "shell_recharge"),
            ("limit", 500),
        ]
        try:
            r = requests.get(
                base,
                params=params,
                headers={
                    "User-Agent": UA,
                    "Accept": "application/json",
                    "Referer": "https://shellretaillocator.geoapp.me/",
                    "Origin": "https://shellretaillocator.geoapp.me",
                },
                timeout=25,
                verify=False,
            )
            if r.status_code != 200:
                return ([], [], depth)
            j = r.json()
            return (j.get("locations") or [], j.get("clusters") or [], depth)
        except Exception:
            return ([], [], depth)

    while q and queries < max_queries:
        batch = []
        while q and len(batch) < 12 and queries < max_queries:
            batch.append(q.popleft())
            queries += 1
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = [ex.submit(ask, b) for b in batch]
            for f in as_completed(futs):
                locs, clusters, depth = f.result()
                for loc in locs:
                    lid = str(loc.get("id"))
                    st = shell_status(loc.get("ev_charger_availability_status"))
                    out[lid] = {"s": st, "a": None, "t": None, "src": "live"}
                if depth < 4:
                    for cl in clusters:
                        b = cl.get("bounds") or {}
                        sw = b.get("sw")
                        ne = b.get("ne")
                        if sw and ne and len(sw) >= 2 and len(ne) >= 2:
                            q.append((sw[0], sw[1], ne[0], ne[1], depth + 1))
        time.sleep(0.02)
    return out


def fetch_chargego():
    base = "https://client.chargego.rs"
    out = {}
    emp_errors = []
    for emp_id, cc in [(1, "RS"), (11, "MK")]:
        s = requests.Session()
        s.headers.update(
            {
                "User-Agent": UA,
                "Accept": "application/json, text/html, */*",
                "Accept-Language": "sr,en;q=0.9",
            }
        )
        try:
            r = s.get(f"{base}/map", timeout=20, verify=False)
            ti = BeautifulSoup(r.text, "html.parser").find("input", {"name": "_token"})
            if not ti:
                emp_errors.append(f"{cc}: missing CSRF token")
                continue
            s.post(
                f"{base}/emp/set",
                data={
                    "_token": ti.get("value"),
                    "empId": str(emp_id),
                    "loginFlag": "",
                    "indexFlag": "",
                },
                headers={"Referer": f"{base}/map", "Origin": base},
                timeout=20,
                verify=False,
                allow_redirects=False,
            )
            r2 = s.get(f"{base}/map", timeout=20, verify=False)
            el = BeautifulSoup(r2.text, "html.parser").find(id="location-data")
            if not el:
                emp_errors.append(f"{cc}: missing location-data")
                continue
            locs = json.loads(el.get("data-locations") or "{}")
            for lid in list(locs.keys()):
                rr = s.get(
                    f"{base}/api/public/locations/location-info/{lid}",
                    headers={"Referer": f"{base}/map", "Accept": "application/json"},
                    timeout=20,
                    verify=False,
                )
                if rr.status_code != 200:
                    continue
                info = rr.json()
                conns = info.get("connectors") or []
                total = len(conns)
                avail = charging = outn = 0
                cmap = {}
                for c in conns:
                    fs = str(c.get("final_status") or c.get("status") or "").lower()
                    cid = str(c.get("conn_id"))
                    if "available" in fs:
                        avail += 1
                        cmap[cid] = "AVAILABLE"
                    elif "out" in fs or "fault" in fs:
                        outn += 1
                        cmap[cid] = "OUT_OF_ORDER"
                    elif "charg" in fs or "occup" in fs:
                        charging += 1
                        cmap[cid] = "CHARGING"
                    else:
                        cmap[cid] = "UNKNOWN"
                st = status_from_counts(total, avail, charging, outn)
                rec = {"s": st, "a": avail, "t": total, "src": "live", "c": cmap}
                out[f"{cc}-{lid}"] = rec
                bare = str(lid)
                if bare not in out or cc == "RS":
                    out[bare] = rec
                time.sleep(0.03)
        except Exception as exc:
            emp_errors.append(f"{cc}: {exc}")
    if emp_errors and not out:
        raise RuntimeError("; ".join(emp_errors))
    return out


def haversine(lat1, lon1, lat2, lon2):
    R = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def main():
    default_ev_map = os.environ.get("EV_MAP_DIR")
    if not default_ev_map:
        default_ev_map = "." if os.path.isdir("./providers") else "/home/david/Радна површина/ev_map"
    default_out = os.environ.get("STATUS_OUT_FILE") or "status_latest.json"

    ap = argparse.ArgumentParser()
    ap.add_argument("--ev-map", default=default_ev_map)
    ap.add_argument("--out", default=default_out)
    ap.add_argument("--ttl", type=int, default=900)
    ap.add_argument("--proxy-radius", type=float, default=80.0)
    args = ap.parse_args()

    providers = load_ev_map(args.ev_map)
    errors = []
    live = {}
    for pid, fn in [
        ("zse", fetch_zse),
        ("agevolt", fetch_agevolt),
        ("greenway", fetch_greenway),
        ("mol", fetch_mol),
        ("shell", fetch_shell),
        ("chargego", fetch_chargego),
    ]:
        try:
            print("fetch", pid)
            live[pid] = fn()
        except Exception as e:
            errors.append(f"{pid}: {e}")
            live[pid] = {}

    aliases = {"omv": "greenway", "lidl": "greenway", "cez": "greenway", "pre": "greenway"}
    non_live = {"eon", "ionity", "tesla", "teapont", "ejoin"}

    index = defaultdict(list)
    for pid, stmap in live.items():
        for sid, st in stmap.items():
            if st.get("s") not in PROXYABLE_STATES:
                continue
            pst = providers.get(pid, {}).get(sid)
            if not pst:
                continue
            lat = pst.get("lat")
            lon = pst.get("lon")
            if lat is None or lon is None:
                continue
            try:
                lat = float(lat)
                lon = float(lon)
            except (TypeError, ValueError):
                continue
            index[(round(lat / 0.001), round(lon / 0.001))].append((lat, lon, pid, sid, st))

    def find_proxy(lat, lon):
        try:
            lat = float(lat)
            lon = float(lon)
        except (TypeError, ValueError):
            return None
        cx = round(lat / 0.001)
        cy = round(lon / 0.001)
        best = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for (plat, plon, ppid, psid, pst) in index.get((cx + dx, cy + dy), []):
                    d = haversine(lat, lon, plat, plon)
                    if d <= args.proxy_radius and (best is None or d < best[0]):
                        best = (d, ppid, psid, pst)
        return best

    out_providers = {}
    for pid, stmap in providers.items():
        if pid.startswith("_") or pid == "all":
            continue
        prov_out = {}
        for sid, st in stmap.items():
            base = None
            via = None
            if pid in live:
                base = live[pid].get(sid)
                if base:
                    base = dict(base)
                    base["src"] = "live"
            elif pid in aliases:
                gw = live.get("greenway", {}).get(sid)
                if gw:
                    base = dict(gw)
                    base["src"] = "live"
                    via = "greenway"
            if base is None:
                if pid in non_live:
                    base = daily_status(st, pid)
                    pr = find_proxy(st.get("lat"), st.get("lon"))
                    if pr:
                        d, ppid, psid, pst = pr
                        base = {
                            "s": pst.get("s"),
                            "a": pst.get("a"),
                            "t": pst.get("t"),
                            "src": "proxy",
                            "px": f"{ppid}:{psid}",
                            "px_dist": round(d, 1),
                        }
                else:
                    base = daily_status(st, pid)
                    base["src"] = "daily"
            rec = {
                "s": base.get("s") or "UNKNOWN",
                "a": base.get("a"),
                "t": base.get("t"),
                "src": base.get("src") or "unknown",
            }
            if base.get("c"):
                rec["c"] = base["c"]
            if base.get("px"):
                rec["px"] = base["px"]
                rec["px_dist"] = base.get("px_dist")
            if via:
                rec["via"] = via
            prov_out[sid] = rec
        out_providers[pid] = {"stations": prov_out}

    meta = {
        "generated_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "ttl_seconds": args.ttl,
        "proxy_radius_m": args.proxy_radius,
        "providers": out_providers,
        "errors": errors,
        "counts": {pid: len(out_providers[pid]["stations"]) for pid in out_providers},
        "note": "src: live=provider API, proxy=live via nearby provider, admin=admin status only, network=network/planned only, daily=stale from ev_map, unknown=no status",
    }
    out_dir = os.path.dirname(os.path.abspath(args.out))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, separators=(",", ":"))
    print("written", args.out, "providers", len(out_providers), "errors", len(errors))


if __name__ == "__main__":
    main()
