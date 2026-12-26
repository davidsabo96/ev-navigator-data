#!/usr/bin/env python3
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ISO2_RE = re.compile(r"^[A-Z]{2}$")
COUNTRY_ALIASES = {"UK": "GB", "EL": "GR"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize_country(raw: Any) -> str:
    val = str(raw or "").strip().upper()
    if not val:
        return "EU"
    if val in COUNTRY_ALIASES:
        return COUNTRY_ALIASES[val]
    if ISO2_RE.match(val):
        return val
    parts = [p for p in re.split(r"[^A-Z]+", val) if ISO2_RE.match(p)]
    if parts:
        candidate = parts[-1]
        return COUNTRY_ALIASES.get(candidate, candidate)
    return "EU"


def normalize_standard(raw_standard: Any, raw_socket: Any, raw_charging: Any, power_kw: float) -> Tuple[str, str]:
    std_u = re.sub(r"[^A-Z0-9]+", "", str(raw_standard or "").upper())
    sock_u = str(raw_socket or "").upper()
    chg_u = str(raw_charging or "").upper()
    if "CCS" in std_u or "COMBO" in std_u:
        return "CCS", "DC"
    if "CHADEMO" in std_u:
        return "CHADEMO", "DC"
    if "TYPE2" in std_u or "MENNEKES" in std_u or std_u == "T2":
        cur = "DC" if ("DC" in chg_u and power_kw >= 40.0) else "AC"
        return "TYPE_2", cur
    if "TESLA" in std_u or "NACS" in std_u:
        return "CCS", "DC" if power_kw >= 40.0 else "AC"
    cur = "DC" if ("DC" in chg_u or "DC" in sock_u or power_kw >= 40.0) else "AC"
    return "OTHER", cur


def safe_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num != num or num < 0.0:
        return None
    return num


def sanitize_slug(raw: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", raw.strip().lower()).strip("_") or "unknown"


def extract_tariffs_from_rows(rows: List[dict], default_currency: str) -> Tuple[List[dict], Optional[float], str, str]:
    currency = default_currency.upper().strip() or "EUR"
    tier_map: Dict[Tuple[str, str, Optional[float]], dict] = {}
    notes: List[str] = []

    def add_tier(method: str, period: str, price_raw: Any, start_raw: Any, cur: str, note: str) -> None:
        price = safe_float(price_raw)
        if price is None:
            return
        start_fee = safe_float(start_raw)
        key = (method, period, round(price, 4))
        if key in tier_map:
            return
        entry: Dict[str, Any] = {"m": method, "p": round(price, 4), "c": cur}
        if period == "offpeak":
            entry["t"] = "offpeak"
        if start_fee is not None and start_fee > 0.0:
            entry["s"] = round(start_fee, 4)
        if note:
            entry["n"] = note[:160]
        tier_map[key] = entry

    for r in rows:
        cur = str(r.get("currency") or currency).upper().strip() or "EUR"
        note = str(r.get("price_note") or "").strip()
        if note and note not in notes:
            notes.append(note)
        add_tier("AD_HOC", "peak", r.get("price_public_incl_vat"), r.get("price_start_peak"), cur, note)
        add_tier("APP", "peak", r.get("price_registered_incl_vat"), r.get("price_start_peak"), cur, note)
        add_tier("AD_HOC", "offpeak", r.get("price_offpeak_public_incl_vat"), r.get("price_start_offpeak"), cur, note)
        add_tier("APP", "offpeak", r.get("price_offpeak_registered_incl_vat"), r.get("price_start_offpeak"), cur, note)
        if cur != "EUR":
            currency = cur

    tariffs = list(tier_map.values())
    rep_price: Optional[float] = None
    for preferred in (("AD_HOC", "peak"), ("APP", "peak"), ("AD_HOC", "offpeak"), ("APP", "offpeak")):
        matches = [t["p"] for t in tariffs if t["m"] == preferred[0] and t.get("t", "peak") == preferred[1]]
        if matches:
            rep_price = min(matches)
            break
    if rep_price is None and tariffs:
        rep_price = min(t["p"] for t in tariffs)
    tariffs.sort(key=lambda t: (t.get("t", "peak") != "peak", t["m"] != "AD_HOC", t["p"]))
    return tariffs[:8], rep_price, currency, (notes[0][:160] if notes else "")


def convert_provider_dataset(provider_id: str, metadata: dict, rows: List[dict], generated_at: str) -> Tuple[dict, dict, List[str]]:
    pid = sanitize_slug(provider_id)
    src_tag = f"provider:{pid}"
    display_name = str(metadata.get("display_name") or provider_id.upper()).strip()
    default_currency = str(metadata.get("currency") or "EUR").upper().strip() or "EUR"
    attribution = f"© {display_name} (provider feed)"
    if metadata.get("source_type"):
        attribution = f"{attribution} · {metadata['source_type']}"

    warnings: List[str] = []
    skipped_invalid = 0
    grouped: Dict[Tuple[str, str], List[dict]] = defaultdict(list)

    for row in rows:
        if not isinstance(row, dict):
            skipped_invalid += 1
            continue
        try:
            lat_f, lon_f = float(row.get("lat")), float(row.get("lon"))
        except (TypeError, ValueError):
            skipped_invalid += 1
            continue
        if not (-90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0) or (abs(lat_f) < 0.01 and abs(lon_f) < 0.01):
            skipped_invalid += 1
            continue
        cc = normalize_country(row.get("country"))
        raw_sid = row.get("station_id")
        sid_key = f"{round(lat_f, 5)}_{round(lon_f, 5)}" if (raw_sid is None or str(raw_sid).strip() == "") else str(raw_sid).strip()
        grouped[(cc, sid_key)].append(row)

    if skipped_invalid > 0:
        warnings.append(f"{pid}: skipped {skipped_invalid} invalid connector rows")

    stations: List[dict] = []
    countries_seen: set[str] = set()
    connector_total = 0
    priced_station_count = 0

    for (cc, ext_sid), srows in sorted(grouped.items()):
        first = srows[0]
        countries_seen.add(cc)
        lat_f, lon_f = round(float(first["lat"]), 5), round(float(first["lon"]), 5)
        op_name = str(first.get("cpo_name") or display_name).strip()[:80]
        st_name = str(first.get("station_name") or f"{op_name} Station").strip()[:120]
        city = str(first.get("city") or "").strip()[:60]
        address = ", ".join(p for p in [str(first.get("street") or "").strip(), str(first.get("postal_code") or "").strip()] if p)[:120]
        network_detail = str(first.get("network_detail") or "").strip()[:80]

        socket_buckets: Dict[Tuple[str, str, float], int] = defaultdict(int)
        statuses: List[str] = []
        max_kw = 0.0
        for r in srows:
            kw = safe_float(r.get("power_kw")) or 0.0
            std, cur_type = normalize_standard(r.get("standard"), r.get("socket_type"), r.get("charging_type"), kw)
            socket_buckets[(std, cur_type, round(kw, 1))] += 1
            max_kw = max(max_kw, kw)
            st_raw = str(r.get("status") or "").strip().upper()
            if st_raw:
                statuses.append(st_raw)
            connector_total += 1

        sockets = [
            {"s": std, "t": cur_type, "c": count, "kw": kw}
            for (std, cur_type, kw), count in sorted(socket_buckets.items(), key=lambda kv: (-kv[0][2], kv[0][0]))
        ]
        st_status = "OUT_OF_ORDER" if (statuses and all(s in ("OUT OF ORDER", "OUT_OF_ORDER", "DISABLED", "UNAVAILABLE", "INOPERATIVE") for s in statuses)) else None
        tariffs, rep_price, currency, fee_note = extract_tariffs_from_rows(srows, default_currency)
        if tariffs:
            priced_station_count += 1

        station_obj: Dict[str, Any] = {
            "id": f"prov_{pid}_{cc.lower()}_{sanitize_slug(ext_sid)[:40]}",
            "ext": ext_sid[:48], "src": src_tag, "n": st_name, "op": op_name,
            "cc": cc, "ct": city, "ad": address, "lat": lat_f, "lon": lon_f,
            "kw": round(max_kw, 1), "oh": "Unknown", "sk": sockets,
        }
        if network_detail: station_obj["net"] = network_detail
        if st_status: station_obj["st"] = st_status
        if rep_price is not None:
            station_obj["p_kwh"] = rep_price
            station_obj["cur"] = currency
            station_obj["psrc"] = src_tag
        if fee_note: station_obj["fee_txt"] = fee_note
        if tariffs: station_obj["tr"] = tariffs
        stations.append(station_obj)

    bundle = {
        "schemaVersion": 2, "providerId": pid, "displayName": display_name,
        "generatedAt": generated_at, "attribution": attribution,
        "stationCount": len(stations), "pricedStationCount": priced_station_count,
        "connectorCount": connector_total, "countries": sorted(countries_seen), "stations": stations,
    }
    meta_out = {
        "id": pid, "displayName": display_name, "countries": sorted(countries_seen),
        "stationCount": len(stations), "connectorCount": connector_total,
        "pricedStationCount": priced_station_count, "currency": default_currency,
        "sourceType": str(metadata.get("source_type") or ""),
        "pricingModels": list(metadata.get("pricing_models") or []),
        "lastUpdatedUtc": str(metadata.get("last_updated_utc") or generated_at),
        "attribution": attribution,
    }
    return bundle, meta_out, warnings


def write_provider_pack(bundle: dict, out_dir: Path) -> Tuple[Path, int, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    pack_path = out_dir / f"provider-{bundle['providerId']}.json.gz"
    with gzip.open(pack_path, "wt", encoding="utf-8", compresslevel=9) as gz:
        json.dump(bundle, gz, ensure_ascii=False, separators=(",", ":"))
    return pack_path, pack_path.stat().st_size, sha256_file(pack_path)


def discover_providers(providers_root: Path, only_id: str = "") -> List[Tuple[str, Path, Path]]:
    found: List[Tuple[str, Path, Path]] = []
    index_path = providers_root / "all_providers.json"
    if index_path.exists():
        index_data = json.loads(index_path.read_text(encoding="utf-8"))
        for entry in index_data.get("providers") or []:
            pid = str(entry.get("id") or "").strip()
            if not pid or (only_id and pid != only_id):
                continue
            rel = str(entry.get("path") or f"providers/{pid}/latest/")
            base = (providers_root / rel).resolve()
            if not base.exists():
                base = (providers_root / rel.removeprefix("providers/")).resolve()
            files = entry.get("files") or {}
            meta_p = base / str(files.get("metadata") or "metadata.json")
            conn_p = base / str(files.get("connectors_json") or "connectors_unified.json")
            if meta_p.exists() and conn_p.exists():
                found.append((pid, meta_p, conn_p))
            else:
                print(f"  ! Skipping '{pid}': missing {meta_p.name} or {conn_p.name} under {base}", flush=True)
        return found

    for child in sorted(providers_root.iterdir()):
        if not child.is_dir() or child.name.startswith("_"):
            continue
        if only_id and child.name != only_id:
            continue
        for candidate_dir in (child / "latest", child):
            meta_p, conn_p = candidate_dir / "metadata.json", candidate_dir / "connectors_unified.json"
            if meta_p.exists() and conn_p.exists():
                found.append((child.name, meta_p, conn_p))
                break
    return found


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--providers-dir", default="")
    parser.add_argument("--single-meta", default="")
    parser.add_argument("--single-connectors", default="")
    parser.add_argument("--provider-id", default="")
    parser.add_argument("--out", required=True)
    parser.add_argument("--release-repo", default="davidsabo96/ev-navigator-data")
    parser.add_argument("--release-tag", default="providers-latest")
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()

    generated_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    jobs: List[Tuple[str, Path, Path]] = []
    if args.single_meta and args.single_connectors:
        meta_p, conn_p = Path(args.single_meta), Path(args.single_connectors)
        meta_data = json.loads(meta_p.read_text(encoding="utf-8"))
        jobs.append((args.provider_id or str(meta_data.get("provider") or meta_p.parent.name), meta_p, conn_p))
    elif args.providers_dir:
        jobs = discover_providers(Path(args.providers_dir), only_id=args.provider_id.strip())
    else:
        raise SystemExit("Provide either --providers-dir or both --single-meta and --single-connectors.")
    if not jobs:
        raise SystemExit("No valid provider datasets found.")

    out_dir = Path(args.out)
    manifest_entries: List[dict] = []
    all_warnings: List[str] = []
    for pid, meta_p, conn_p in jobs:
        meta_data = json.loads(meta_p.read_text(encoding="utf-8"))
        rows = json.loads(conn_p.read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            raise SystemExit(f"Provider '{pid}' connectors JSON must be an array.")
        bundle, meta_out, warnings = convert_provider_dataset(pid, meta_data, rows, generated_at)
        all_warnings.extend(warnings)
        if args.validate_only:
            print(f"  ✓ VALID {pid}: {bundle['stationCount']} stations ({bundle['pricedStationCount']} priced)", flush=True)
            continue
        pack_path, size_bytes, digest = write_provider_pack(bundle, out_dir)
        base_url = f"https://github.com/{args.release_repo}/releases/download/{args.release_tag}"
        manifest_entries.append({
            **meta_out, "fileName": pack_path.name,
            "downloadUrl": f"{base_url}/{pack_path.name}",
            "sizeBytes": size_bytes, "sha256": digest,
        })
        print(f"  ✓ PACKED {pid}: {bundle['stationCount']} stations ({size_bytes / 1024:.1f} KB)", flush=True)

    for w in all_warnings:
        print(f"  ! WARN: {w}", flush=True)

    if not args.validate_only:
        out_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = out_dir / "providers-manifest.json"
        merged_by_id: Dict[str, dict] = {}
        if args.provider_id.strip() and manifest_path.exists():
            try:
                old_m = json.loads(manifest_path.read_text(encoding="utf-8"))
                for old_entry in old_m.get("providers") or []:
                    if old_entry.get("id"):
                        merged_by_id[str(old_entry["id"])] = old_entry
            except Exception:
                pass
        for e in manifest_entries:
            merged_by_id[str(e["id"])] = e
        final_providers = sorted(merged_by_id.values(), key=lambda e: str(e.get("displayName", "")).lower())
        manifest = {
            "schemaVersion": 1, "version": generated_at[:10].replace("-", ""),
            "generatedAt": generated_at, "releaseRepo": args.release_repo,
            "releaseTag": args.release_tag,
            "totalStations": sum(int(e.get("stationCount") or 0) for e in final_providers),
            "providers": final_providers,
        }
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Done: {len(manifest_entries)} packed ({len(final_providers)} total in manifest) -> {manifest_path}", flush=True)


if __name__ == "__main__":
    main()
