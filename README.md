# EV Navigator — Europe EV Chargers Data & Project Site

Public **data-only** repository for **EV Navigator** (the Android app source code lives separately in a private repository).

## What This Repository Hosts
1. **GitHub Releases (`chargers-europe-latest`)** — weekly refreshed, compact offline EV charging station bundle for Europe:
   - `manifest.json` — metadata, station count, file size, SHA-256 checksum, attribution
   - `europe-chargers.json.gz` — gzipped JSON stream imported locally into the app's Room/SQLite database
2. **GitHub Pages** — public project homepage and Privacy Policy:
   - Home: `https://davidsabo96.github.io/ev-navigator-data/`
   - Privacy Policy: `https://davidsabo96.github.io/ev-navigator-data/privacy.html`

## Manifest URL (Paste Into EV Navigator → Offline Maps)
```text
https://github.com/davidsabo96/ev-navigator-data/releases/download/chargers-europe-latest/manifest.json
```

## Quick Setup (1 Minute)
1. Push the files from this folder to a **public** GitHub repository named `ev-navigator-data`.
2. Enable **GitHub Pages**: **Settings → Pages → Source: Deploy from a branch → `main` / `/ (root)`**.
3. Create a fine-grained GitHub token (**Settings → Developer settings → Fine-grained tokens**):
   - Repository access: **Only select repositories → `ev-navigator-data`**
   - Permissions: **Contents → Read and write**
4. In your **private** `EV_map` repository (**Settings → Secrets and variables → Actions**):
   - **Variable** `DATA_RELEASE_REPO` = `davidsabo96/ev-navigator-data`
   - **Secret** `DATA_RELEASE_TOKEN` = *(the fine-grained token above)*
   - *(Optional)* **Secret** `OPEN_CHARGE_MAP_API_KEY` = *(your key from openchargemap.org)*
5. Run **Actions → Build Europe EV Chargers Bundle → Run workflow** in `EV_map`.

## Data Attribution & Licensing
- Map & charging station data: **© OpenStreetMap contributors, ODbL**
- Optional station enrichment: **Open Charge Map (CC BY 4.0)**
- Vector map tiles in the app: **OpenFreeMap**

No private source code, user data, passwords, or API keys are ever stored in this repository.
