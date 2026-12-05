"""Zelf-updatecheck en veilige in-place upgrade via GitHub Releases of Git."""

from __future__ import annotations

from dataclasses import dataclass
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

import requests

APP_REPO_OWNER = "simkin"
APP_REPO_NAME = "toon-root-windows"
RELEASES_PAGE_URL = f"https://github.com/{APP_REPO_OWNER}/{APP_REPO_NAME}/releases"
LATEST_RELEASE_API_URL = f"https://api.github.com/repos/{APP_REPO_OWNER}/{APP_REPO_NAME}/releases/latest"
_ALLOWED_ZIP_HOSTS = (
    "api.github.com",
    "github.com",
    "codeload.github.com",
    "objects.githubusercontent.com",
)


@dataclass(frozen=True)
class UpdateCheckResult:
    """Uitkomst van een controle op een nieuwere versie op GitHub."""

    ok: bool
    update_available: bool
    current_version: str
    latest_version: str
    release_url: str
    zip_url: str
    published_at: str
    notes: str
    message: str


def parse_version_tuple(version_str: str) -> tuple[int, ...]:
    """Zet een tag als 'v1.0.4' om naar een vergelijkbare integer-tuple (1, 0, 4)."""
    clean = (version_str or "").strip()
    if clean.lower().startswith("v"):
        clean = clean[1:].strip()
    if not clean:
        return ()
    core = clean.split("-", 1)[0].split("+", 1)[0]
    parts = [p.strip() for p in core.split(".") if p.strip()]
    if not parts or not all(re.fullmatch(r"\d+", p) for p in parts):
        return ()
    return tuple(int(p) for p in parts)


def is_newer_version(latest: str, current: str) -> bool:
    """Controleer of 'latest' strikt nieuwer is dan 'current'."""
    t_latest = parse_version_tuple(latest)
    t_current = parse_version_tuple(current)
    if not t_latest or not t_current:
        return False
    width = max(len(t_latest), len(t_current))
    p_latest = t_latest + (0,) * (width - len(t_latest))
    p_current = t_current + (0,) * (width - len(t_current))
    return p_latest > p_current


def check_for_app_update(current_version: str, timeout: float = 4.0) -> UpdateCheckResult:
    """Controleer via GitHub Releases API of er een nieuwere release beschikbaar is."""
    clean_cur = (current_version or "").strip().lstrip("vV") or "0.0.0"
    headers = {
        "User-Agent": f"{APP_REPO_NAME}/{clean_cur}",
        "Accept": "application/vnd.github+json",
    }
    try:
        resp = requests.get(LATEST_RELEASE_API_URL, headers=headers, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("Onverwachte GitHub-release response")
    except requests.HTTPError as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in (403, 429):
            msg = "GitHub API rate-limit bereikt bij updatecontrole; controleer later opnieuw."
        elif status == 404:
            msg = "Nog geen gepubliceerde GitHub-release gevonden."
        else:
            msg = f"Updatecontrole mislukt (HTTP {status or 'fout'})."
        return UpdateCheckResult(
            ok=False,
            update_available=False,
            current_version=clean_cur,
            latest_version=clean_cur,
            release_url=RELEASES_PAGE_URL,
            zip_url="",
            published_at="",
            notes="",
            message=msg,
        )
    except (requests.RequestException, ValueError) as exc:
        return UpdateCheckResult(
            ok=False,
            update_available=False,
            current_version=clean_cur,
            latest_version=clean_cur,
            release_url=RELEASES_PAGE_URL,
            zip_url="",
            published_at="",
            notes="",
            message=f"Geen internet of GitHub onbereikbaar ({exc}).",
        )

    tag = str(data.get("tag_name") or "").strip()
    if not tag or not parse_version_tuple(tag):
        return UpdateCheckResult(
            ok=False,
            update_available=False,
            current_version=clean_cur,
            latest_version=clean_cur,
            release_url=RELEASES_PAGE_URL,
            zip_url="",
            published_at="",
            notes="",
            message="GitHub-release bevat geen geldig versienummer.",
        )

    latest_clean = tag.lstrip("vV")
    release_url = str(data.get("html_url") or f"{RELEASES_PAGE_URL}/tag/{tag}").strip()
    zip_url = str(
        data.get("zipball_url")
        or f"https://api.github.com/repos/{APP_REPO_OWNER}/{APP_REPO_NAME}/zipball/{tag}"
    ).strip()
    pub_raw = str(data.get("published_at") or data.get("created_at") or "").strip()
    pub_date = pub_raw[:10] if len(pub_raw) >= 10 else ""
    notes = str(data.get("body") or "").strip()
    avail = is_newer_version(latest_clean, clean_cur)

    if avail:
        msg = f"Nieuwe versie beschikbaar: v{latest_clean} (huidige: v{clean_cur})."
    else:
        msg = f"Je gebruikt al de nieuwste versie (v{clean_cur})."

    return UpdateCheckResult(
        ok=True,
        update_available=avail,
        current_version=clean_cur,
        latest_version=latest_clean,
        release_url=release_url,
        zip_url=zip_url,
        published_at=pub_date,
        notes=notes,
        message=msg,
    )


def _is_safe_zip_member(member_name: str) -> bool:
    norm = member_name.replace("\\", "/")
    if not norm or norm.startswith("/") or ":" in norm.split("/", 1)[0]:
        return False
    parts = [p for p in norm.split("/") if p]
    return ".." not in parts


def _is_allowed_github_zip_url(url: str) -> bool:
    low = (url or "").strip().lower()
    if not low.startswith("https://"):
        return False
    host = low[8:].split("/", 1)[0].split(":", 1)[0]
    return any(host == h or host.endswith(f".{h}") for h in _ALLOWED_ZIP_HOSTS)


def _git_upgrade(app_root: Path, expected_tag: str) -> tuple[bool, str]:
    git_exe = shutil.which("git")
    if not git_exe:
        return False, "Git-map gedetecteerd maar 'git' ontbreekt in PATH; werk bij via GitHub Releases."

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    def _run_git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [git_exe, "-C", str(app_root), *args],
            capture_output=True,
            text=True,
            timeout=25.0,
            check=False,
            creationflags=creationflags,
        )

    st = _run_git("status", "--porcelain", "--untracked-files=no")
    if st.returncode != 0:
        return False, f"Git-status controle mislukt: {(st.stderr or st.stdout).strip()}"
    if st.stdout.strip():
        return (
            False,
            "Er staan lokale wijzigingen in deze git-map. Commit/stash die eerst of download de nieuwe release handmatig.",
        )

    ft = _run_git("fetch", "--tags", "--force", "origin")
    if ft.returncode != 0:
        return False, f"Git fetch mislukt: {(ft.stderr or ft.stdout).strip()}"

    branch_chk = _run_git("symbolic-ref", "-q", "HEAD")
    if branch_chk.returncode != 0:
        co = _run_git("checkout", "main")
        if co.returncode != 0:
            return False, f"Kon niet overschakelen naar branch 'main': {(co.stderr or co.stdout).strip()}"

    pull = _run_git("pull", "--ff-only", "origin", "main")
    if pull.returncode != 0:
        return False, f"Git pull --ff-only mislukt: {(pull.stderr or pull.stdout).strip()}"

    tag_label = f"v{expected_tag.lstrip('vV')}" if expected_tag else "nieuwste versie"
    return True, f"Applicatie via Git bijgewerkt naar {tag_label}. Herstart om de update te gebruiken."


def _zip_upgrade(
    app_root: Path,
    zip_url: str,
    expected_tag: str,
    timeout: float = 20.0,
) -> tuple[bool, str]:
    if not _is_allowed_github_zip_url(zip_url):
        return False, "Ongeldige download-URL voor update-pakket."

    headers = {"User-Agent": APP_REPO_NAME}
    try:
        resp = requests.get(zip_url, headers=headers, timeout=timeout)
        resp.raise_for_status()
        raw_zip = resp.content
    except requests.RequestException as exc:
        return False, f"Downloaden van update-pakket mislukt: {exc}"

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_zip))
    except zipfile.BadZipFile:
        return False, "Gedownload update-pakket is geen geldig ZIP-archief."

    with zf, tempfile.TemporaryDirectory(prefix="toon_root_upg_") as tmpdir:
        tmp_path = Path(tmpdir)
        top_dirs: set[str] = set()
        for info in zf.infolist():
            if not _is_safe_zip_member(info.filename):
                return False, f"Onveilig pad in update-archief geblokkeerd: {info.filename}"
            norm = info.filename.replace("\\", "/").strip("/")
            if norm:
                top_dirs.add(norm.split("/", 1)[0])

        if len(top_dirs) != 1:
            return False, "Onverwachte archiefstructuur in update-ZIP."

        root_prefix = next(iter(top_dirs))
        extracted_root = tmp_path / root_prefix
        zf.extractall(tmp_path)

        if not (extracted_root / "toon_root_windows.py").is_file() or not (
            extracted_root / "toon_root" / "__init__.py"
        ).is_file():
            return False, "Update-archief mist kernbestanden (toon_root_windows.py / toon_root)."

        for src in extracted_root.rglob("*"):
            rel = src.relative_to(extracted_root)
            if any(part in (".git", "__pycache__") for part in rel.parts):
                continue
            dst = app_root / rel
            if src.is_dir() and not src.is_symlink():
                dst.mkdir(parents=True, exist_ok=True)
            elif src.is_file() and not src.is_symlink():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)

    tag_label = f"v{expected_tag.lstrip('vV')}" if expected_tag else "nieuwste versie"
    return True, f"Bestanden bijgewerkt naar {tag_label}. Herstart om de nieuwe versie te laden."


def perform_app_upgrade(
    app_root: Path,
    zip_url: str,
    expected_tag: str = "",
    timeout: float = 20.0,
) -> tuple[bool, str]:
    """Voer een veilige in-place upgrade uit (via Git indien aanwezig, anders standalone release-ZIP)."""
    root_path = Path(app_root).resolve()
    if (root_path / ".git").exists() and shutil.which("git"):
        return _git_upgrade(root_path, expected_tag)
    return _zip_upgrade(root_path, zip_url, expected_tag, timeout=timeout)
