# Toon 1 & 2 Root Assistent (Windows)

Een Nederlandstalige Windows-GUI en **zelfvoorzienende** lokale DNS/HTTP-servertool om zowel een **Eneco Toon 1 (`qb2`)** als **Toon 2 (`nxt`)** te activeren en te rooten (firmware `4.9.x recovery`, `5.x` en `6.x`), inclusief automatische **UniFi Network** (lokaal én Cloud Connector) of **handmatige niet-UniFi router**-ondersteuning.

> [!WARNING]
> Gebruik dit hulpmiddel uitsluitend op je eigen netwerk en je eigen Toon-apparaat. Het aanpassen van DNS, VLAN's, Wi-Fi-profielen en firmware gebeurt op eigen risico.

---

## Functionaliteit

- **Zelfvoorzienende Toon 1 & Toon 2 root-infrastructuur in Python (geen externe DNS-library of Raspberry Pi nodig):**
  - **Lokale UDP DNS-server (`LocalDNSServer`)** op poort `53`:
    - Onderschept `feed.hae.int` en verwijst naar het gekozen laptop-IP.
    - Blokkeert `iot.eu-west-1.amazonaws.com` en `iot.amazonaws.com` (`0.0.0.0`).
    - Stuurt overige DNS-verzoeken door naar een upstream DNS-server (standaard `1.1.1.1`).
  - **Service Center HTTP-server** op poort `31080` (emuleert JWT-tokens, `getInformationForActivationCode`, `RegisterQuby`, `CheckFirmwareUpdate` en `GetUpgrade`-injectie).
  - **Payload & Asset HTTP-server** (standaard poort `8081`, met **automatische selectie van een vrije poort** als `8081` bezet is):
    - Serveert het gekozen payload-script op `/payload.sh` met automatische **CRLF → Unix LF-normalisatie** (zodat BusyBox `sh` nooit struikelt over Windows-regeleindes) en vult automatisch het actieve laptop-IP + de gekozen payload-poort in (`__PAYLOAD_BASE_URL__`).
    - Bundelt en host lokaal in [toon_root/assets/](toon_root/assets/) (volledig zonder directe GitHub/internet-afhankelijkheid voor de Toon):
      - `dropbear_2015.71-r0_qb2.ipk` (SSH-server voor **Toon 1**)
      - `dropbear_2014.66-r0_cortexa9hf-vfp-neon.ipk` (SSH-server voor **Toon 2**)
      - `update-rooted.sh` (`ToonSoftwareCollective`, gebruikt `TOON_LOCAL_ASSETS_URL` voor lokale levering)
      - `tsc` + `tsc.md5` (`ToonSoftwareCollective/tscSettings`)
      - `toonstore.tar.gz` + `toonstore-version.txt` (`ToonSoftwareCollective/toonstore`)
      - `cacert.pem` + `cacert.pem.sha256` (`curl.se` CA-certificaten)
    - Firmware-specifieke `resources-<arch>-<versie>.zip` bestanden worden door de laptop op aanvraag transparant gecachet in `%USERPROFILE%\.toon_root_cache` en lokaal aan de Toon geserveerd (zodat zelfs een Toon op een geïsoleerd VLAN zonder direct internet alle bestanden via jouw laptop krijgt).
- **Live voortgang, `/rsrc/log`-polling & SSH-hand-off:**
  - In **Tab 3 (`3. Payload & Uitvoering`)** staan kant-en-klare presets (**Root-payload Toon 1 & 2 (zelfvoorzienend)**, **Test-payload (schermmelding + GUI herstart)**, **Diagnose-payload** en **Laad Payload-bestand...**), plus een duidelijke badge welke payload actief is.
  - Presets of bewerkingen in de editor worden ook direct live doorgevoerd als de lokale server al draait.
  - Zodra de Toon de payload ophaalt, pollt de GUI automatisch `http://<Toon-IP>/rsrc/log`, streamt alle regels naar **Live Logs**, toont het **`ssh root@<Toon-IP>`** commando (wachtwoord `toon`) met **Kopieer SSH** en **Open SSH**.
- **Twee router-werkmodi in de GUI:**
  1. **UniFi Router (Integration API v1):**
     - Ondersteuning voor **lokale UniFi OS-consoles** én **UniFi Cloud Connector** (`api.ui.com`).
     - Ophalen van alle sites onder je beheer.
     - Kiezen tussen een **bestaand Wi-Fi-netwerk tijdelijk aanpassen** (met vergrendelde basisvelden en herstel naar originele instellingen bij opschonen) of een **tijdelijk nieuw test-VLAN + Wi-Fi-netwerk aanmaken**.
     - **1-klik `Sync UniFi VLAN DNS -> Laptop-IP`:** krijgt je laptop via DHCP een ander IP (bijv. `.20`) dan vooraf ingesteld (`.10`), dan werk je de UniFi DHCP DNS in één klik bij zonder statische Windows-IP-instellingen.
     - **Lokaal opgeslagen site-profielen** (`~/.toon_root_profiles.json`) waarbij UniFi API-keys versleuteld worden opgeslagen via **Windows DPAPI**.
  2. **Andere router (handmatig / niet-UniFi):**
     - Vervangt de UniFi-instellingen door concrete instructies voor elke andere router/Wi-Fi, inclusief advies voor een tijdelijk Wi-Fi-netwerk en de exacte DNS-instelling (`<laptop-IP>`).
- **Preflight & Windows-robuustheid:**
  - Automatische detectie van actief laptop-IPv4, standaardgateway, virtuele adapters en **automatische controle op Windows Defender Firewall-regels** (`ToonRoot-DNS`, `ToonRoot-ServiceCenter`, `ToonRoot-Payload`, incl. poortcheck bij gewijzigde Payload-poort).
  - Slimme `UDP/53`-poortresolutie: als Windows ICS (`SharedAccess`) of een andere service op `0.0.0.0:53` zit, wordt waar mogelijk specifiek op het gekozen laptop-IPv4 gebonden in plaats van direct te blokkeren.
  - Knoppen voor **Administrator-herstart**, **Poort 53-diagnose** (`get_port_owners`), **Windows Firewall-regel** toevoegen (met automatische aanbod bij starten als Admin) en kopiëren van alle meldingen/commando's.
  - **Lokale zelftest** die DNS, Service Center (`31080`) en de actieve Payload-poort end-to-end test vóór je de Toon verbindt.

---

## Vereisten

- **Besturingssysteem:** Windows 10 / Windows 11 (Administrator-rechten nodig voor UDP-poort `53` en eventuele firewallregels).
- **Python:** Python 3.11+ met `tkinter` (standaard inbegrepen bij de officiële Windows Python-installer).
- **Python-dependencies** (zie [requirements.txt](requirements.txt)):
  - `requests>=2.31.0`
  - `urllib3>=2.0.0`
- **Netwerk & Wi-Fi:**
  - Laptop in hetzelfde netwerk / test-VLAN als het (tijdelijke) Wi-Fi-netwerk waarmee de Toon wordt verbonden.
  - **2.4 GHz WPA2-Personal** aanbevolen (verplicht voor Toon 1; Toon 2 ondersteunt zowel 2.4 GHz als 5 GHz). Schakel eventuele *Client/AP-isolatie* uit.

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
   - Kies het IPv4-adres van je laptop (bij voorkeur het adres dat bereikbaar is vanuit het Toon-Wi-Fi-netwerk).
   - Controleer Administrator-status, Poort `53`, Firewall en poort `31080` + Payload-poort.
   - Gebruik indien nodig de ingebouwde herstelknoppen (Administrator-herstart, Poort 53-diagnose, Firewall-regel).

2. **Tab 2 — `2. Router / Wi-Fi Setup`**
   - Kies **UniFi Router** (Lokaal of Cloud Connector `api.ui.com`) óf **Andere router (handmatig)**.
   - Bij UniFi: test verbinding, selecteer je site, en kies of je een **bestaand Wi-Fi-netwerk tijdelijk aanpast** of een **tijdelijk nieuw test-VLAN + Wi-Fi** aanmaakt (met DNS ingesteld op jouw laptop-IP).
   - Bij andere routers: volg de getoonde instructies om op je router (tijdelijk) Wi-Fi + DHCP-DNS naar `<laptop-IP>` in te stellen.

3. **Tab 3 — `3. Payload & Uitvoering`**
   - Klik op **Start DNS + 31080/Payload** en eventueel op **Zelftest Servers**.
   - Laat voor een eerste test **Test-payload (scherm + herstart GUI)** staan, of klik direct op **Root-payload (Toon 1 & 2, zelfvoorzienend)** (of laad een eigen `.sh`-script via **Laad Payload-bestand...**).
   - **Niet-geactiveerde Toon?** Doorloop de activatiewizard met een willekeurige 10-teken activatiecode → accepteer lege instellingen → **wacht 10 seconden en haal de stroom eraf** → klik na herstart op *Klaar*/*Finish* → ga daarna naar **Instellingen → Software**.
   - **Geactiveerde Toon?** Ga op de Toon naar **Instellingen → Software** (of herstart eerst de Toon) en wacht tot `GetUpgrade` en `/payload.sh` zijn afgehandeld.
   - Volg de live `/rsrc/log`-voortgang en verbind na afloop via **`ssh root@<Toon-IP>`** (wachtwoord: `toon`).
   - Ruim via **Stop Servers & Ruim Test-VLAN/Wi-Fi Op** eventuele tijdelijke UniFi-aanpassingen weer op.

4. **Tab 4 — `4. Live Logs`**
   - Volg alle DNS-queries, HTTP Boxtalk/payload-requests, `/rsrc/log`-regels en eventuele foutmeldingen realtime (kopieerbaar naar het klembord).

---

## Veelvoorkomende problemen (Troubleshooting)

- **Toon 2 op firmware `5.xx.100` (AWS IoT testgroep) of Toon reageert niet op `:31080`:**
  - Voor **Toon 2**: voer de factory recovery terug naar firmware `4.9.x` uit (houd de resetknop onderaan het scherm ingedrukt tijdens het opstarten, tik op het scherm zodra recovery verschijnt en blijf de resetknop vasthouden totdat hij over 3 seconden opnieuw opstart).
  - Voor **al-geactiveerde Toons**: komt er wél DNS op `feed.hae.int` binnen maar blijft `:31080` stil? Blokkeer dan tijdelijk `TCP/443` (OpenVPN) en `TCP/8883` (MQTT) voor de Toon op je router tot `GetUpgrade` verstuurd is (en hef die blokkade weer op voor internettoegang van `update-rooted.sh`).
- **Poort 53 (`UDP/53`) bezet of toegang geweigerd:**
  - Start de app via `start_toon_root.bat` of vanuit een Administrator-terminal.
  - Controleer via **DNS & Poort Hulp** of Windows Internet Connection Sharing (`SharedAccess`), WSL2 / Hyper-V DNS of een andere lokale DNS-service actief is.
- **Payload-poort (`8081`) bezet:**
  - De tool kiest automatisch een vrije poort en verwerkt die direct in zowel de injectie als `__PAYLOAD_BASE_URL__` in het payload-script.
- **Toon kan de laptop niet bereiken vanaf Wi-Fi:**
  - Controleer of **Windows Firewall** verkeer toestaat op `UDP/53`, `TCP/31080` en de gekozen Payload-poort, en zet *Client Isolation* / *Guest Policy* op het gebruikte Wi-Fi-netwerk uit.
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
│   ├── assets/                 # Lokaal gebundelde Toon 1 & 2 packages/scripts
│   │   ├── cacert.pem                                   # Mozilla CA-bundel (+ .sha256)
│   │   ├── dropbear_2014.66-r0_cortexa9hf-vfp-neon.ipk  # SSH voor Toon 2 (nxt)
│   │   ├── dropbear_2015.71-r0_qb2.ipk                  # SSH voor Toon 1 (qb2)
│   │   ├── toonstore.tar.gz                             # ToonStore release (+ toonstore-version.txt)
│   │   ├── tsc                                          # TSC helper script (+ tsc.md5)
│   │   └── update-rooted.sh                             # TSC post-root fixes (-f, lokaal of online)
│   ├── dns_server.py           # Pure-Python RFC 1035 UDP DNS-server
│   ├── gui.py                  # Tkinter GUI (4 tabbladen, high-contrast clam-thema)
│   ├── http_servers.py         # Service Center (31080) & Payload/Asset HTTP-server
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

Alle unit tests gebruiken Python's ingebouwde `unittest`-module (geen `pytest` nodig):

```powershell
python -B -m unittest discover -s tests -v
```

---

## Credits & Bronnen

Deze Windows-tool bouwt voort op onderzoek, scripts, activatiemethodes en root-pakketten uit de Toon-community:

- **timkoers/Root-A-Toon** — payload-flow, Boxtalk/Service Center-injectie en `dropbear`-pakketten voor Toon 1 (`qb2`) en Toon 2 (`nxt`):
  [https://github.com/timkoers/Root-A-Toon](https://github.com/timkoers/Root-A-Toon)
- **ToonSoftwareCollective/Root-A-Toon-USB-Stick** — activatie- en wizardstappen, Toon-meldingen via `bxt`, poort-80 `/rsrc/log` voortgangsmethode en uitgebreide Toon 1/2-documentatie:
  [https://github.com/ToonSoftwareCollective/Root-A-Toon-USB-Stick](https://github.com/ToonSoftwareCollective/Root-A-Toon-USB-Stick)
- **ToonSoftwareCollective** — `Root-A-Toon` & `update-rooted.sh`:
  [https://github.com/ToonSoftwareCollective/Root-A-Toon](https://github.com/ToonSoftwareCollective/Root-A-Toon)
