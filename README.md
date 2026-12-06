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
- Twee Python-pakketten uit [requirements.txt](requirements.txt): `requests` en `urllib3` (worden door [start_toon_root.bat](start_toon_root.bat) zo nodig automatisch via `pip` geïnstalleerd)
- **OpenSSH-client (`ssh.exe`)**: standaard ingebouwd in Windows 10/11 (nodig voor `Test Root (Bewijs)`, `Open SSH` en firmware-updates; de tool controleert dit bij Stap 1 en geeft aanwijzingen als hij ontbreekt)
- **Geen `git` nodig:** als standalone ZIP te gebruiken (ook de ingebouwde zelf-update gebruikt zonder `git` automatisch de GitHub release-ZIP)
- Een Wi-Fi-netwerk waarop de Toon en jouw laptop met elkaar kunnen praten:
  - Voor **Toon 1** is **2.4 GHz (WPA2)** verplicht (5 GHz werkt niet op Toon 1).
  - Voor **Toon 2** werkt zowel 2.4 GHz als 5 GHz (2.4 GHz zonder Band Steering blijft het veiligst).
  - Eventuele *Client Isolation* / *Guest Policy* moet uitstaan.

---

## Installatie & starten

### Zonder Git (aanbevolen voor de meeste gebruikers)
1. Download de nieuwste versie via [GitHub Releases](https://github.com/simkin/toon-root-windows/releases/latest) en pak het ZIP-bestand uit (bijv. naar `C:\toon-root`).
2. Dubbelklik op [start_toon_root.bat](start_toon_root.bat). Dit script vraagt automatisch om Administrator-rechten, zoekt een werkende Python-installatie (waarbij de Windows Store-stub wordt overgeslagen) en installeert indien nodig automatisch `requirements.txt` via `pip`.

### Met Git / vanaf terminal
```powershell
git clone https://github.com/simkin/toon-root-windows.git
cd toon-root
.\start_toon_root.bat
```

Rechtstreeks vanuit een Administrator-terminal starten (als `requests` al geïnstalleerd is) kan ook:

```powershell
pip install -r requirements.txt
python -B toon_root_windows.py
```

---

## Hoe gebruik je het?

### Stap 1 — Controleer je laptop
1. Kies bovenaan het IPv4-adres van de netwerkkaart waarmee je straks op hetzelfde netwerk zit als de Toon. De standaard Payload-poort is `80` en het `<Ver>`-veld gebruikt de korte 16-teken hostnaam `r.t` (`7.;curl r.t|sh;;`, exact even kort als `1.1`), die onze DNS-server automatisch omzet naar jouw laptop-IP; laat het vinkje voor `1.1` (`1.0.0.1`) **uit** achter een normale router, UniFi of GL.iNet Opal (dat is alleen zinvol als je een hotspot/static route voor `1.0.0.1` hebt). Laat **Upstream DNS** gerust op `1.1.1.1` staan (niet aanpassen naar je laptop-IP): dit veld wordt alleen gebruikt voor eventuele internetdomeinen als er WAN is, en de hele tool werkt ook **volledig offline zonder internet/WAN** (nieuwe FreeToon/ReToon releases haalt Windows zelf op of komen uit de meegeleverde offline bundel).
2. Kijk de checklist na. De app controleert automatisch beheerdersrechten, IP/gateway, poorten, Windows Firewall-regels én of **OpenSSH-client (`ssh`)** en **PowerShell** aanwezig zijn (met concrete aanwijzingen als iets ontbreekt). Onderaan staan directe knoppen om **Windows Firewall Openzetten** uit te voeren of via **DNS & Poort Hulp** te zien wat poort `53` bezet houdt. Ook bij het starten van de servers controleert de tool nogmaals je firewallregels en kan hij ze via UAC direct voor je toevoegen.

### Stap 2 — Stel je Wi-Fi / DNS in
Kies bovenaan één van de twee opties:

- **UniFi Router of UniFi Cloud Connector (`api.ui.com`):**
  Vul je console-URL (of kies Cloud Connector) en `X-API-Key` in. Profielen en keys kun je lokaal bewaren (versleuteld met Windows DPAPI in `%USERPROFILE%\.toon_root_profiles.json`). Na verbinden kun je een tijdelijk test-VLAN + nieuw test-Wi-Fi aanmaken, of een bestaand Wi-Fi tijdelijk aan dat test-VLAN koppelen. Krijgt je laptop na het omzetten van Wi-Fi via DHCP een ander IP (bijv. `.20`), klik dan op Tab 1 op **Sync UniFi VLAN DNS -> Laptop-IP**.
- **Andere router (handmatig):**
  De tool geeft op maat geschreven instructies met jouw laptop-IP. Maak op je eigen router bij voorkeur tijdelijk een apart 2.4 GHz Wi-Fi aan en zet daar de primaire DHCP DNS-server op jouw laptop-IP (en laat de secundaire DNS leeg).

### Stap 3 — Servers starten & Toon rooten
1. Klik op **Start DNS + 31080/Payload** (en eventueel op **Zelftest Servers** om te testen of DNS, `:31080` en de Payload-poort lokaal werken).
2. Standaard staat **Root-payload (Toon 1 & 2, zelfvoorzienend)** geselecteerd zodat Toon direct wordt geroot en niet per ongeluk alleen de testmelding krijgt. Wil je toch eerst veilig testen of de Toon-opdracht aankomt zonder iets aan Toon te wijzigen, klik dan eerst op **Test-payload (scherm + herstart GUI)** en schakel daarna terug naar **Root-payload**.
   - Optioneel kun je daaronder meteen kiezen om **FreeToon** (snelle, moderne LVGL-interface voor iedereen, 100% omkeerbaar) of **ReToon** (**vooral interessant als je al Home Assistant gebruikt in huis** — wandpaneel met HA-dashboards, MQTT en Z-Wave JS; volgens de makers nog in testfase) als ToonStore-app mee te installeren, en optioneel direct na het rooten te laten starten.
   - Standaard haalt de app voor **FreeToon** en **ReToon** eerst de nieuwste release (met versienummer en datum) op van GitHub naar `%USERPROFILE%\.toon_root_cache`; zonder internet (of als je dat uitvinkt) valt hij automatisch terug op de gebundelde pakketten (`freetoon` `1.0.9` van `2026-11-24` en `retoon` `1.0.18` van `2026-11-17`).
3. Verbind je Toon met het ingestelde Wi-Fi:
   - **Nog niet geactiveerde Toon (activatiewizard):** klik op *Activeren*, vul een willekeurige code van 10 tekens in (zo nodig herhalen), accepteer het scherm met lege instellingen, **wacht 10 seconden en haal even de stroom eraf**. Na herstart druk je rechtsboven op *Klaar*/*Finish*, en ga je naar **Instellingen → Software**.
   - **Al geactiveerde Toon:** ga op de Toon naar **Instellingen → Software** (of herstart eerst de Toon).
4. Volg de voortgang in **Stap 3B**: de tool bewaakt automatisch elke fase (DNS, Service Center `:31080`, activatie/`GetUpgrade`, payload en script-afronding) en toont bij een blokkade zelf een begeleide melding met directe actieknoppen (*Windows Firewall Openzetten*, *Activatie & Netwerk Hulp*, *Controleer Router / DNS*, *Test Lokale Servers*), zonder dat je zelf *Live Logs* hoeft uit te pluizen. Voor handmatige uitleg staat daar ook **Activatie & Recovery Hulp**.
5. Zodra de Toon `/payload.sh` heeft opgehaald, zie je de uitvoer-mijlpalen live op regel `5.` en in **Live Logs** (uitgelezen vanaf `http://<Toon-IP>/rsrc/log`). Stap 5 wordt daarna **pas `[OK] Root BEWEZEN`** nadat een automatische live SSH-check (`uid=0`, Dropbear, `/usr/bin/tsc`, `activated=1`) én een controle zonder `[WARN]`/`[FAIL]` slagen. De app slaat ook een hostname-profiel (`toon`, `qb-...`, zonder oud IP vast te pinnen) op in `%USERPROFILE%\.ssh\config`, terwijl **Kopieer SSH** en **Open SSH** altijd een los PowerShell-venster met alle benodigde legacy-opties openen (compatibel met Dropbear `2014.66`/`2015.71`, oudere OpenSSH en Windows-paden met spaties). Met **Test Root (Bewijs)** kun je die volledige controle op elk moment opnieuw draaien.
6. Wil je een oudere `4.9.x` recovery-firmware (waarop het extra TSC-tabblad in *Instellingen* nog ontbreekt) daarna bijwerken naar bijv. `5.49.19` of `6.3.30`? Zet Toon via **Stop Servers & Ruim Test-VLAN/Wi-Fi Op** weer op je gewone thuis-Wi-Fi met internet, klik op **Update Toon Firmware (SSH)** en draai stap **1. Controleer Vereisten** (controleert SSH, vrije ruimte `/ >= 10 MB`, normale DNS, GitHub-internet, vereiste Toon-commando's incl. automatische `route`/`busybox`-fallback voor `ip`, en blokkeert optie `-f` op `< 4.16`). Klik daarna op **2. Start Update in PowerShell SSH**: kies bij een eerdere onderbreking `no` (schone start), vul bijv. `6.3.30` of `5.49.19` in, antwoord exact `yes` op alle 3 de bevestigingsvragen en geef na afloop `reboot`.
7. Klik na afloop op **Stop Servers & Ruim Test-VLAN/Wi-Fi Op** zodat je router en Wi-Fi weer teruggaan naar de oude staat.
- **Zelf-update:** Rechtsboven naast **Credits** controleert de app bij opstarten (of via **Check Update**) op nieuwe GitHub Releases en kan bij zowel `git clone`- als ZIP-installaties automatisch upgraden en herstarten.

---

## Als het niet meteen lukt

- **Toon haalt na `GetUpgrade` de payload niet op (`4.x` vs `5.x` / `5.xx.100`):**
  De tool probeert altijd eerst gewoon de `GetUpgrade`-injectie uit te voeren. Alleen als `/payload.sh` uitblijft, toont **Stap 3B** het advies dat bij jouw model en gedetecteerde firmware hoort:
  - **Toon 2 (`nxt`) op `5.xx.100` (of blokkerende `5.x`):** zet de Toon 2 terug naar de ingebouwde recovery-firmware (`4.9.x`): houd de resetknop onderaan het scherm ingedrukt tijdens het opstarten, tik zodra het recovery-scherm verschijnt op het scherm, en blijf de resetknop vasthouden tot de melding komt dat de Toon over 3 seconden opnieuw opstart.
  - **Toon 1 (`qb2`) op blokkerende firmware:** Toon 1 heeft geen `4.9.x` recovery-knop; als de injectie op `qb2` geblokkeerd wordt, is een alternatieve rootmethode zoals `ToonRooter` / SD-kaart nodig.
- **Wel DNS-verzoek (`feed.hae.int`) / `GetUpgrade`, maar Toon haalt payload niet op of meldt *Service center niet bereikbaar*:**
  - Gebruik op Tab 1 standaard Payload-poort `80` met de korte 16-teken host `r.t` (`7.;curl r.t|sh;;`) zodat de GetUpgrade-buffer nooit volloopt. Heb je op een hotspot/router expliciet een route voor `1.0.0.1` naar je laptop, dan kun je het vinkje `Korte injectie 1.1` proberen. Poort `31080` is alleen een fallback als iets op Windows poort `80` bezet houdt.
  - Gebruik je een travelrouter zoals een **GL.iNet Opal**: zet **DNS Rebinding Protection** UIT (*Network -> DNS*, anders blokkeert de router `feed.hae.int -> lokaal IP`), zet **AP / Client Isolation** UIT (geen Guest Wi-Fi), en haal tijdelijk **WAN / internet** los (of blokkeer `TCP/443` en `TCP/8883`) totdat de payload is binnengehaald.
  - Maakt de Toon na meerdere pogingen helemaal geen contact meer? Haal de Toon **10 seconden van de stroom**, controleer of het **Laptop-IP** op Tab 1 en in de router-DNS nog gelijk zijn, en test desnoods `http://<Laptop-IP>/payload.sh` op een telefoon op hetzelfde Wi-Fi.
- **Poort 53 (`UDP/53`) al in gebruik op Windows:**
  Vaak komt dat door *Internet Connection Sharing* (`SharedAccess`), WSL2/Hyper-V of een lokale DNS-tool (AdGuard, Tailscale). De app probeert automatisch specifiek op je gekozen laptop-IP te binden in plaats van `0.0.0.0:53`; lukt dat nog steeds niet, gebruik dan **DNS & Poort Hulp** op Tab 1.
- **Toon kan de laptop niet bereiken:**
  Windows zet een nieuw test-Wi-Fi vaak op *Openbaar netwerk*, waarbij inkomend verkeer geblokkeerd wordt. Gebruik **Windows Firewall Openzetten** op Tab 1 en controleer of *Client Isolation* op het Wi-Fi uitstaat.

---

## Wat zit erin en hoe werkt het onder de motorkap?

Alle benodigde root-scripts in deze repo zijn herschreven in POSIX `sh` voor BusyBox op de Toon (op basis van de community-documentatie):

- [toon_root/dns_server.py](toon_root/dns_server.py) — kleine pure-Python UDP DNS-server (`feed.hae.int` & `r.t` / `r.t.*` → laptop-IP, AWS IoT → `0.0.0.0`, rest asynchroon doorgestuurd met lusbeveiliging).
- [toon_root/protocol.py](toon_root/protocol.py) & [toon_root/http_servers.py](toon_root/http_servers.py) — fake Service Center (`31080`, JWT/Boxtalk/`GetUpgrade`/`RegisterQuby`) + Payload/Asset-webserver (standaard op poort `80` voor de 16-teken `7.;curl r.t|sh;;`-opdracht, met fallback naar `31080`). Zorgt ook voor Unix LF-regeleindes en caching in `%USERPROFILE%\.toon_root_cache`.
- [toon_root/network_utils.py](toon_root/network_utils.py), [toon_root/unifi_client.py](toon_root/unifi_client.py), [toon_root/profile_store.py](toon_root/profile_store.py) & [toon_root/updater.py](toon_root/updater.py) — Windows-netwerk-/poort-/firewallchecks, live `Test Root (Bewijs)` SSH-probe, hostname-gebonden `~/.ssh/config`, UniFi Local/Cloud VLAN- en Wi-Fi-automatisering, DPAPI-profielopslag en GitHub Release zelf-update.
- [toon_root/assets/toon_apply_root.sh](toon_root/assets/toon_apply_root.sh) — installeert vanaf je eigen laptop-server `dropbear` (voor Toon 1 `qb2` of Toon 2 `nxt`), zet wachtwoord `toon`, schakelt Quby-VPN en telemetrie uit (met pauzeren van `happ_scsync` voor behoud van activatie), opent `iptables` (`22`/`80`), werkt `/etc/chrony.conf`, `/etc/hosts`, CA-certificaten en ToonStore bij, en installeert de helperdaemon (met idempotente `/tmp/toon_root_done`-beveiliging).
- [toon_root/assets/tsc_helper.sh](toon_root/assets/tsc_helper.sh) — beknopte `/usr/bin/tsc`-daemon voor `/tmp/tsc.command` (ToonStore installatie/verwijdering, Toon 2 sensoren naar `/qmf/www/tsc/sensors`, SSH-firewallbewaking).
- De overige binaire/statische assets in [toon_root/assets/](toon_root/assets/) zijn de twee `dropbear_*.ipk`-pakketten, `toonstore.tar.gz` (`5.2.3`), `freetoon.tar.gz` (`1.0.9`), `retoon.tar.gz` (`1.0.18`) en `cacert.pem`.

Voor het draaien van de **54 unit- en contracttests**:

```powershell
python -B -m unittest discover -s tests -v
```

---

## Credits

Deze tool bouwt voort op het werk en onderzoek van de Toon-community:

- **timkoers/Root-A-Toon** — oorspronkelijke Service Center-injectie en `dropbear`-pakketten: [https://github.com/timkoers/Root-A-Toon](https://github.com/timkoers/Root-A-Toon)
- **ToonSoftwareCollective/Root-A-Toon-USB-Stick** — activatieflow, `/rsrc/log`-feedback en Toon 1/2-documentatie: [https://github.com/ToonSoftwareCollective/Root-A-Toon-USB-Stick](https://github.com/ToonSoftwareCollective/Root-A-Toon-USB-Stick)
- **ToonSoftwareCollective/Root-A-Toon** — ToonStore en het Toon-mod-ecosysteem: [https://github.com/ToonSoftwareCollective/Root-A-Toon](https://github.com/ToonSoftwareCollective/Root-A-Toon)
- **ToonSoftwareCollective/update-rooted** — interactief en veilig firmware upgraden op een al geroote Toon via SSH: [https://github.com/ToonSoftwareCollective/update-rooted](https://github.com/ToonSoftwareCollective/update-rooted)
- **ToonSoftwareCollective/freetoon** (gebaseerd op werk van IerlandFan & `ToonzDev/freetoon-lvgl`) — FreeToon launcher & moderne C/LVGL-interface: [https://github.com/ToonSoftwareCollective/freetoon](https://github.com/ToonSoftwareCollective/freetoon) & [https://github.com/ToonzDev/freetoon-lvgl](https://github.com/ToonzDev/freetoon-lvgl)
- **ToonSoftwareCollective/ReToon** (`ReToon-images`) — ReToon Home Assistant wandpaneel-OS: [https://github.com/ToonSoftwareCollective/ReToon](https://github.com/ToonSoftwareCollective/ReToon) & [https://github.com/ToonSoftwareCollective/ReToon-images](https://github.com/ToonSoftwareCollective/ReToon-images)
