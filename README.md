# Toon Root Assistent (Windows)

Een Windows-tool waarmee je een **Eneco Toon 1 (`qb2`)** of **Toon 2 (`nxt`)** vanaf een normale Windows-laptop kunt activeren en rooten — zonder aparte Raspberry Pi, Linux-installatie of USB-stick.

De app draait tijdelijk een lokale DNS-server (`UDP/53`) en een nagebootst Service Center (`TCP/31080`) op je laptop, zet desgewenst automatisch een apart test-VLAN en Wi-Fi op via je UniFi-router, en levert daarna SSH (`dropbear`) en root-aanpassingen rechtstreeks vanaf je eigen machine.

> [!NOTE]
> Gebruik deze tool alleen op je eigen netwerk en je eigen Toon. Het wijzigen van DNS, VLAN's en firmware gebeurt op eigen risico.

---

## Screenshots

| 1. Systeemcontrole & IP | 2. Router / UniFi-setup |
| :---: | :---: |
| ![Preflight en laptop-IP](docs/screenshots/tab1_preflight.png) | ![UniFi en handmatige router-setup](docs/screenshots/tab2_unifi.png) |

| 3. Payload, live voortgang & SSH |
| :---: |
| ![Payload en uitvoering](docs/screenshots/tab3_payload.png) |

---

## Wat heb je nodig?

- Windows 10 of 11 (Administrator-rechten zijn nodig om poort `53` te openen)
- Python 3.11 of hoger (standaard Windows-installer, inclusief `tkinter`)
- Twee Python-pakketten uit [requirements.txt](requirements.txt): `requests` en `urllib3`
- Een Wi-Fi-netwerk waarop de Toon en jouw laptop met elkaar kunnen praten:
  - Voor **Toon 1** is **2.4 GHz (WPA2)** verplicht (5 GHz werkt niet op Toon 1).
  - Voor **Toon 2** werkt zowel 2.4 GHz als 5 GHz (2.4 GHz zonder Band Steering blijft het veiligst).
  - Eventuele *Client Isolation* / *Guest Policy* moet uitstaan.

---

## Installatie & starten

```powershell
git clone https://github.com/simkin/toon-root-windows.git
cd toon-root-windows
pip install -r requirements.txt
```

Start de tool bij voorkeur via [start_toon_root.bat](start_toon_root.bat). Dat script vraagt automatisch om Administrator-rechten en zoekt je Python-installatie op (waarbij de kapotte Windows Store `python.exe`-stub wordt overgeslagen).

Rechtstreeks vanuit een Administrator-terminal starten kan ook:

```powershell
python -B toon_root_windows.py
```

---

## Hoe gebruik je het?

### Stap 1 — Controleer je laptop
1. Kies bovenaan het IPv4-adres van de netwerkkaart waarmee je straks op hetzelfde netwerk zit als de Toon.
2. Kijk de checklist na. Als de firewall of poort `53` een aandachtspunt geeft, staan onderaan directe knoppen om Windows Firewall open te zetten of te zien wat poort `53` bezet houdt (**DNS & Poort Hulp**).

### Stap 2 — Stel je Wi-Fi / DNS in
Kies bovenaan één van de twee opties:

- **UniFi Router of UniFi Cloud Connector (`api.ui.com`):**
  Vul je console-URL (of kies Cloud Connector) en `X-API-Key` in. Profielen en keys kun je lokaal bewaren (versleuteld met Windows DPAPI in `%USERPROFILE%\.toon_root_profiles.json`). Na verbinden kun je een tijdelijk test-VLAN + nieuw test-Wi-Fi aanmaken, of een bestaand Wi-Fi tijdelijk aan dat test-VLAN koppelen. Krijgt je laptop na het omzetten van Wi-Fi via DHCP een ander IP (bijv. `.20`), klik dan op Tab 1 op **Sync UniFi VLAN DNS -> Laptop-IP**.
- **Andere router (handmatig):**
  De tool geeft op maat geschreven instructies met jouw laptop-IP. Maak op je eigen router bij voorkeur tijdelijk een apart 2.4 GHz Wi-Fi aan en zet daar de primaire DHCP DNS-server op jouw laptop-IP (en laat de secundaire DNS leeg).

### Stap 3 — Servers starten & Toon rooten
1. Klik op **Start DNS + 31080/Payload** (en eventueel op **Zelftest Servers** om te testen of DNS, `:31080` en de Payload-poort lokaal werken).
2. Wil je eerst veilig controleren of de command-injection op jouw Toon binnenkomt? Laat dan **Test-payload (scherm + herstart GUI)** staan. Voor het echte rooten klik je op **Root-payload (Toon 1 & 2, zelfvoorzienend)**.
   - Optioneel kun je daaronder meteen kiezen om **FreeToon** (snelle, moderne LVGL-interface voor iedereen, 100% omkeerbaar) of **ReToon** (**vooral interessant als je al Home Assistant gebruikt in huis** — wandpaneel met HA-dashboards, MQTT en Z-Wave JS; volgens de makers nog in testfase) als ToonStore-app mee te installeren, en optioneel direct na het rooten te laten starten.
   - Standaard haalt de app voor **FreeToon** en **ReToon** eerst de nieuwste release (met versienummer en datum) op van GitHub naar `%USERPROFILE%\.toon_root_cache`; zonder internet (of als je dat uitvinkt) valt hij automatisch terug op de gebundelde pakketten (`freetoon` `1.0.9` van `2026-11-24` en `retoon` `1.0.18` van `2026-11-17`).
3. Verbind je Toon met het ingestelde Wi-Fi:
   - **Nog niet geactiveerde Toon (activatiewizard):** klik op *Activeren*, vul een willekeurige code van 10 tekens in (zo nodig herhalen), accepteer het scherm met lege instellingen, **wacht 10 seconden en haal even de stroom eraf**. Na herstart druk je rechtsboven op *Klaar*/*Finish*, en ga je naar **Instellingen → Software**.
   - **Al geactiveerde Toon:** ga op de Toon naar **Instellingen → Software** (of herstart eerst de Toon).
4. Zodra de Toon `/payload.sh` heeft opgehaald, leest de tool live `http://<Toon-IP>/rsrc/log` uit in **Live Logs**. Daarna kun je direct inloggen via **`ssh root@<Toon-IP>`** (wachtwoord: `toon`) met de knoppen **Kopieer SSH** of **Open SSH**.
5. Klik na afloop op **Stop Servers & Ruim Test-VLAN/Wi-Fi Op** zodat je router en Wi-Fi weer teruggaan naar de oude staat.

---

## Als het niet meteen lukt

- **Toon 2 op firmware `5.xx.100` reageert niet (AWS IoT-groep):**
  Zet de Toon 2 eerst terug naar de ingebouwde recovery-firmware (`4.9.x`): houd de resetknop onderaan het scherm ingedrukt tijdens het opstarten, tik zodra het recovery-scherm verschijnt op het scherm, en blijf de resetknop vasthouden tot de melding komt dat de Toon over 3 seconden opnieuw opstart.
- **Wel DNS-verzoek (`feed.hae.int`) / `GetUpgrade`, maar Toon haalt payload niet op of meldt *Service center niet bereikbaar*:**
  - Gebruik als Payload-poort op Tab 1 standaard `31080` (zelfde poort als Service Center — voorkomt extra firewall- of travelrouter-blokkades).
  - Zit er internet op je (travel)router? Haal de internet-/WAN-verbinding tijdelijk los of blokkeer `TCP/443` en `TCP/8883` voor de Toon op je router tot de payload is opgehaald (zodat OpenVPN/IoT niet tussendoor overneemt).
  - Controleer of laptop en Toon in hetzelfde subnet zitten zonder *Client/AP Isolation* en test desnoods `http://<Laptop-IP>:31080/payload.sh` in de browser van een telefoon op hetzelfde Wi-Fi.
- **Poort 53 (`UDP/53`) al in gebruik op Windows:**
  Vaak komt dat door *Internet Connection Sharing* (`SharedAccess`), WSL2/Hyper-V of een lokale DNS-tool (AdGuard, Tailscale). De app probeert automatisch specifiek op je gekozen laptop-IP te binden in plaats van `0.0.0.0:53`; lukt dat nog steeds niet, gebruik dan **DNS & Poort Hulp** op Tab 1.
- **Toon kan de laptop niet bereiken:**
  Windows zet een nieuw test-Wi-Fi vaak op *Openbaar netwerk*, waarbij inkomend verkeer geblokkeerd wordt. Gebruik **Windows Firewall Openzetten** op Tab 1 en controleer of *Client Isolation* op het Wi-Fi uitstaat.

---

## Wat zit erin en hoe werkt het onder de motorkap?

Alle benodigde root-scripts in deze repo zijn herschreven in POSIX `sh` voor BusyBox op de Toon (op basis van de community-documentatie):

- [toon_root/dns_server.py](toon_root/dns_server.py) — kleine pure-Python UDP DNS-server (`feed.hae.int` → laptop-IP, AWS IoT → `0.0.0.0`, rest doorgestuurd).
- [toon_root/http_servers.py](toon_root/http_servers.py) — fake Service Center (`31080`) + Payload/Asset-webserver (standaard gedeeld op `31080` of naar keuze een aparte TCP-poort). Zorgt ook voor Unix LF-regeleindes en transparante caching van `resources-<arch>-<versie>.zip` in `%USERPROFILE%\.toon_root_cache`.
- [toon_root/assets/toon_apply_root.sh](toon_root/assets/toon_apply_root.sh) — installeert vanaf je eigen laptop-server `dropbear` (voor Toon 1 `qb2` of Toon 2 `nxt`), zet wachtwoord `toon`, schakelt Quby-VPN en telemetrie uit, werkt `/etc/chrony.conf`, `/etc/hosts`, CA-certificaten en ToonStore bij, en installeert de helperdaemon.
- [toon_root/assets/tsc_helper.sh](toon_root/assets/tsc_helper.sh) — beknopte `/usr/bin/tsc`-daemon voor `/tmp/tsc.command` (ToonStore installatie/verwijdering, Toon 2 sensoren naar `/qmf/www/tsc/sensors`, SSH-firewallbewaking).
- De overige binaire/statische assets in [toon_root/assets/](toon_root/assets/) zijn de twee `dropbear_*.ipk`-pakketten, `toonstore.tar.gz` (`5.2.3`), `freetoon.tar.gz` (`1.0.9`), `retoon.tar.gz` (`1.0.18`) en `cacert.pem`.

Voor het draaien van de unit tests:

```powershell
python -B -m unittest discover -s tests -v
```

---

## Credits

Deze tool bouwt voort op het werk en onderzoek van de Toon-community:

- **timkoers/Root-A-Toon** — oorspronkelijke Service Center-injectie en `dropbear`-pakketten: [https://github.com/timkoers/Root-A-Toon](https://github.com/timkoers/Root-A-Toon)
- **ToonSoftwareCollective/Root-A-Toon-USB-Stick** — activatieflow, `/rsrc/log`-feedback en Toon 1/2-documentatie: [https://github.com/ToonSoftwareCollective/Root-A-Toon-USB-Stick](https://github.com/ToonSoftwareCollective/Root-A-Toon-USB-Stick)
- **ToonSoftwareCollective/Root-A-Toon** — ToonStore en het Toon-mod-ecosysteem: [https://github.com/ToonSoftwareCollective/Root-A-Toon](https://github.com/ToonSoftwareCollective/Root-A-Toon)
- **ToonSoftwareCollective/freetoon** (gebaseerd op werk van IerlandFan & `ToonzDev/freetoon-lvgl`) — FreeToon launcher & moderne C/LVGL-interface: [https://github.com/ToonSoftwareCollective/freetoon](https://github.com/ToonSoftwareCollective/freetoon) & [https://github.com/ToonzDev/freetoon-lvgl](https://github.com/ToonzDev/freetoon-lvgl)
- **ToonSoftwareCollective/ReToon** (`ReToon-images`) — ReToon Home Assistant wandpaneel-OS: [https://github.com/ToonSoftwareCollective/ReToon](https://github.com/ToonSoftwareCollective/ReToon) & [https://github.com/ToonSoftwareCollective/ReToon-images](https://github.com/ToonSoftwareCollective/ReToon-images)
