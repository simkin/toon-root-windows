# Toon v1 Root Assistent (Windows)

Een Nederlandstalige Windows-GUI en lokale DNS/HTTP-servertool om een **Eneco Toon v1** te rooten via DNS-hijacking (`feed.hae.int`), inclusief automatische **UniFi Network** (lokaal én Cloud Connector) of **handmatige niet-UniFi router**-ondersteuning.

> [!WARNING]
> Gebruik dit hulpmiddel uitsluitend op je eigen netwerk en je eigen Toon-apparaat. Het aanpassen van DNS, VLAN's, Wi-Fi-profielen en firmware gebeurt op eigen risico.

---

## Functionaliteit

- **Volledige lokale Toon v1 root-infrastructuur in Python (geen externe DNS-library nodig):**
  - **Lokale UDP DNS-server (`LocalDNSServer`)** op poort `53`:
    - Onderschept `feed.hae.int` en verwijst naar het gekozen laptop-IP.
    - Blokkeert `iot.eu-west-1.amazonaws.com` en `iot.amazonaws.com` (`0.0.0.0`).
    - Stuurt overige DNS-verzoeken door naar een upstream DNS-server (standaard `1.1.1.1`).
  - **Service Center HTTP-server** op poort `31080` (simuleert het Boxtalk / Activatie- / Update-protocol met `feed.hae.int`).
  - **Payload HTTP-server** (standaard poort `8081`, met **automatische selectie van een vrije poort** als `8081` bezet is — de gekozen poort wordt automatisch in het payload-script en de activatierespons verwerkt).
- **Twee router-werkmodi in de GUI:**
  1. **UniFi Router (Integration API v1):**
     - Ondersteuning voor **lokale UniFi OS-consoles** én **UniFi Cloud Connector** (`api.ui.com`).
     - Ophalen van alle sites onder je beheer.
     - Kiezen tussen een **bestaand Wi-Fi-netwerk tijdelijk aanpassen** (met vergrendelde basisvelden en herstel naar originele instellingen bij opschonen) of een **tijdelijk nieuw test-VLAN + Wi-Fi-netwerk aanmaken**.
     - **Lokaal opgeslagen site-profielen** (`~/.toon_root_profiles.json`) waarbij UniFi API-keys versleuteld worden opgeslagen via **Windows DPAPI**.
  2. **Andere router (handmatig / niet-UniFi):**
     - Vervangt de UniFi-instellingen door concrete instructies voor elke andere router/Wi-Fi, inclusief advies voor een tijdelijk Wi-Fi-netwerk en de exacte DNS-instelling (`<laptop-IP>`).
- **Preflight & Windows-robuustheid:**
  - Automatische detectie van actief laptop-IPv4, standaardgateway en virtuele adapters.
  - Slimme `UDP/53`-poortresolutie: als Windows ICS (`SharedAccess`) of een andere service op `0.0.0.0:53` zit, wordt waar mogelijk specifiek op het gekozen laptop-IPv4 gebonden in plaats van direct te blokkeren.
  - Knoppen voor **Administrator-herstart**, **Poort 53-diagnose** (`get_port_owners`), **Windows Firewall-regel** toevoegen en kopiëren van alle meldingen/commando's.
  - **Lokale zelftest** die zowel DNS als Service Center (`31080`) en de actieve Payload-poort end-to-end test vóór je de Toon verbindt.

---

## Vereisten

- **Besturingssysteem:** Windows 10 / Windows 11 (Administrator-rechten nodig voor UDP-poort `53` en eventuele firewallregels).
- **Python:** Python 3.11+ met `tkinter` (standaard inbegrepen bij de officiële Windows Python-installer).
- **Python-dependencies** (zie [requirements.txt](requirements.txt)):
  - `requests>=2.31.0`
  - `urllib3>=2.0.0`
- **Netwerk:** Een laptop in hetzelfde netwerk / test-VLAN als het (tijdelijke) Wi-Fi-netwerk waarmee de Toon v1 wordt verbonden, en de lokale Toon-payloadbestanden (`dropbear`, `sftp-server`, `uImage`, etc. — niet meegeleverd in deze repo) op het moment van flashen/rooten.

---

## Installatie

1. Clone de repository:
   ```powershell
   git clone https://github.com/simkin/toon-root-windows.git
   cd toon-root-windows
   ```

2. Installeer de Python-dependencies:
   ```powershell
   pip install -r requirements.txt
   ```

---

## Starten

### Optie A: Via de Windows-launcher (aanbevolen)

Dubbelklik op [start_toon_root.bat](start_toon_root.bat) of voer in PowerShell/CMD uit:

```bat
start_toon_root.bat
```

De batch-launcher:
- vraagt automatisch om **Administrator-rechten (UAC)** zodat DNS-poort `53` gebruikt kan worden;
- zoekt een echte Python-installatie (en slaat de niet-werkende Windows Store `WindowsApps`-stub over).

### Optie B: Rechtstreeks met Python

Open een terminal **als Administrator** en start:

```powershell
python -B toon_root_windows.py
```

Voor een snelle startcontrole zonder GUI te openen:

```powershell
python -B toon_root_windows.py --check
```

---

## Stappenplan in de GUI

De applicatie leidt je via 4 tabbladen en een 6-stappenvoortgangsbalk door het proces:

1. **Tab 1 — `1. Preflight & Laptop-IP`**
   - Kies het IPv4-adres van je laptop (bij voorkeur het vaste/LAN-adres dat bereikbaar is vanuit het Toon-Wi-Fi-netwerk).
   - Controleer Administrator-status, Poort `53`, Firewall en poort `31080` + Payload-poort.
   - Gebruik indien nodig de ingebouwde herstelknoppen (Administrator-herstart, Poort 53-diagnose, Firewall-regel).

2. **Tab 2 — `2. Router / Wi-Fi Setup`**
   - Kies **UniFi Router** (Lokaal of Cloud Connector `api.ui.com`) óf **Andere router (handmatig)**.
   - Bij UniFi: test verbinding, selecteer je site, en kies of je een **bestaand Wi-Fi-netwerk tijdelijk aanpast** of een **tijdelijk nieuw test-VLAN + Wi-Fi** aanmaakt (met DNS ingesteld op jouw laptop-IP).
   - Bij andere routers: volg de getoonde instructies om op je router (tijdelijk) Wi-Fi + DHCP-DNS naar `<laptop-IP>` in te stellen.

3. **Tab 3 — `3. Payload & Uitvoering`**
   - Kies je payload-map en controleer de Service Center- (`31080`) en Payload-poort (`8081` of automatisch vrijgekozen poort).
   - Start de lokale **DNS + Payload servers**, voer desgewenst de **Lokale zelftest** uit en monitor binnenkomende verzoeken.
   - Na afloop kun je via de cleanup-actie tijdelijke UniFi-resources verwijderen of het aangepaste Wi-Fi-netwerk weer herstellen.

4. **Tab 4 — `4. Live Logs`**
   - Volg alle DNS-queries, HTTP Boxtalk/payload-requests en eventuele foutmeldingen realtime (kopieerbaar naar het klembord).

---

## Veelvoorkomende problemen (Troubleshooting)

- **Poort 53 (`UDP/53`) bezet of toegang geweigerd:**
  - Start de app via `start_toon_root.bat` of vanuit een Administrator-terminal.
  - Controleer via de knop **Poort 53 Diagnose** of Windows Internet Connection Sharing (`SharedAccess`), WSL2 / Hyper-V DNS of een andere lokale DNS-service actief is.
  - De applicatie probeert automatisch specifiek aan het gekozen laptop-IPv4 te binden als `0.0.0.0:53` bezet is; zo niet, dan toont de diagnose welke service/PID de poort vasthoudt.
- **Payload-poort (`8081`) bezet:**
  - In tabblad 3 (of via de automatische poortselectie) kiest de tool automatisch een vrije poort en past die toe op zowel de Payload HTTP-server als het gegenereerde download-script.
- **Toon kan de laptop niet bereiken vanaf Wi-Fi:**
  - Controleer of **Windows Firewall** verkeer toestaat op `UDP/53`, `TCP/31080` en de gekozen Payload-poort voor je huidige netwerkprofiel (Privé/Openbaar), en controleer of Client Isolation / Guest Policy uitstaat op het gebruikte Wi-Fi-netwerk.
- **Opgeslagen UniFi-profielen verwijderen:**
  - Profielen en instellingen worden lokaal buiten de repository opgeslagen in je gebruikersmap:
    - `%USERPROFILE%\.toon_root_profiles.json` (API-keys versleuteld met Windows DPAPI)
    - `%USERPROFILE%\.toon_root_settings.json`

---

## Projectstructuur

```text
toon-root/
├── toon_root_windows.py        # CLI/GUI entrypoint (--check ondersteuning)
├── start_toon_root.bat         # Windows launcher met UAC-verhoging & Python-detectie
├── requirements.txt            # Python-dependencies (requests, urllib3)
├── toon_root/
│   ├── __init__.py             # Publieke package-exports
│   ├── dns_server.py           # Pure-Python RFC 1035 UDP DNS-server
│   ├── gui.py                  # Tkinter GUI (4 tabbladen, high-contrast clam-thema)
│   ├── http_servers.py         # Service Center (31080) & Payload HTTP-server
│   ├── network_utils.py        # IPv4, gateway, poortchecks, UDP/53 bind-resolutie, admin-check
│   ├── profile_store.py        # Site-profielen met Windows DPAPI-versleuteling
│   ├── protocol.py             # Toon Boxtalk XML-parser, responses & JWT-helpers
│   └── unifi_client.py         # UniFi Integration API v1 (lokaal & Cloud Connector)
└── tests/                      # Unit tests (unittest)
    ├── test_dns_server.py
    ├── test_gui.py
    ├── test_http_servers.py
    ├── test_network_utils.py
    ├── test_profile_store.py
    ├── test_protocol.py
    └── test_unifi_client.py
```

---

## Tests draaien

Alle 34 unit tests gebruiken Python's ingebouwde `unittest`-module (geen `pytest` nodig):

```powershell
python -B -m unittest discover -s tests -v
```
