# Data Contract — Providers (naši scrape-ovani izvori)

Ovi podaci su ODDELJENI od OSM-a i drugih platformi koje aplikacija već koristi.
Ne mešati izvore. U aplikaciji voditi kao poseban sloj: `providers`.

## Hijerarhija
- `providers/all_providers.json` — indeks svih provajdera
- `providers/<provider>/latest/metadata.json` — datum, broj zapisa, izvori
- `providers/<provider>/latest/connectors.csv` / `.json` — 1 red = 1 konektor
- `providers/<provider>/latest/stations.csv` / `.json` — 1 red = 1 lokacija

## Zajedničke kolone (connectors)
Obavezno mapirati u aplikaciji:
- source (ZSE | AgeVolt)
- country (SK | CZ)
- city, street
- lat, lon (WGS84 decimalni stepeni)
- station_id, station_name
- connector_id (jedinstven unutar stanice)
- socket_type (AC | DC)
- standard (npr. IEC_62196_T2, CCS, CHAdeMO, Mennekes Type 2)
- charging_type (AC | DC | Ultra | DriveX)
- power_kw
- status (AVAILABLE | CHARGING | INOPERATIVE | UNKNOWN | OUTOFORDER)
- currency (EUR | CZK)
- vat_pct
- price_public_incl_vat — cena za gosta / javnu, SA DPH, €/kWh
- price_registered_incl_vat — cena za registrovanog, SA DPH, €/kWh (može biti null)
- price_offpeak_public_incl_vat — noćna/offpeak, ako postoji
- price_offpeak_registered_incl_vat — noćna/offpeak za registrovanog
- price_start_peak — ZSE START program (peak), samo ZSE mreža
- price_start_offpeak — ZSE START program (offpeak)
- network_detail — npr. ZSE-ZSE-EON, ZSE-HomeRoaming_SK-ROAMING, AgeVolt-AGV
- pricing_model — ZSE_programs | ZSE_roaming_app_price | AgeVolt_OCPI_public
- price_note — napomena (parking, radno vreme, roaming)

## Važno za tumačenje cena
- ZSE mreža (network_detail sadrži "ZSE-ZSE"): price_public = GUEST, price_registered = ECO, price_start_* = START.
- ZSE HomeRoaming_SK (network_detail sadrži "HomeRoaming_SK"):
  price_public = ZSE app cena (ono što ZSE naplaćuje svom korisniku na partnerskoj stanici).
  Direktna cena partnera NIJE ovde — dolazi tek kad obradimo tog partnera direktno.
- AgeVolt (OCPI 2.2.1): price_public = javna OCPI cena SA DPH (vat% uključen).
  price_registered = ista vrednost (OCPI ne razlikuje gosta/registrovanog).

## Deduplikacija
AgeVolt SK lokacije mogu se preklapati sa ZSE HomeRoaming_SK (ZSE ima roaming ugovor sa AgeVolt mrežom).
To je očekivano — u aplikaciji možeš prikazati oba reda (različiti izvori/cene) ili spojiti po
koordinatama (npr. unutar 50 m) i čuvati obe cene.

## Obavezno u aplikaciji
- Prikazati "poslednje ažuriranje" iz metadata.json (last_updated_utc).
- Ne prikazivati podatke kao OSM; izvor je "providers/<id>".
- Za prikaz cene: preferirati price_public_incl_vat (gost). Registrovani samo ako je poznat.
