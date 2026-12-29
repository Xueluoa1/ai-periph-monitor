"""Synchronous update checks for UI workers. Only open a browser on explicit request."""
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import webbrowser
from urllib.error import HTTPError

if __package__:
    from . import app_version
else:
    import app_version

VERSION_MANIFEST_URL = "https://dl.xueluo.online/dl/monitor-version.json"
SILENT_CHECK_INTERVAL_SECONDS = 24 * 60 * 60
MAX_MANIFEST_BYTES = 256 * 1024
_NUMBER = r"(0|[1-9][0-9]*)"
_IDS = r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*"
_VERSION = re.compile(rf"[vV]?{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:-({_IDS}))?(?:\+{_IDS})?")
_state_lock = threading.Lock()


class ManifestNetworkError(Exception):
    """Transport or HTTP failure."""


class ManifestFormatError(ValueError):
    """Invalid manifest or unsafe URL."""


def parse_semver(version: str) -> tuple[int, int, int, tuple]:
    match = isinstance(version, str) and _VERSION.fullmatch(version)
    if not match:
        raise ValueError("Invalid semantic version")
    major, minor, patch, pre = match.groups()
    parts = tuple(pre.split(".")) if pre else ()
    if any(p.isdigit() and len(p) > 1 and p.startswith("0") for p in parts):
        raise ValueError("Invalid numeric prerelease identifier")
    return int(major), int(minor), int(patch), parts


def _precedence(version):
    major, minor, patch, pre = parse_semver(version)
    # Numeric identifiers sort before text. Compare digit count first to avoid overflow.
    identifiers = tuple((0, len(p), p) if p.isdigit() else (1, p) for p in pre)
    return major, minor, patch, not pre, identifiers


def compare_versions(a: str, b: str) -> int:
    left, right = _precedence(a), _precedence(b)
    return (left > right) - (left < right)


def is_newer_version(latest: str, current: str) -> bool:
    return compare_versions(latest, current) > 0


def _validate_url(url):
    if not isinstance(url, str) or re.search(r"[\s\x00-\x1f\x7f\\]", url):
        raise ManifestFormatError()
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        if (parsed.scheme not in ("http", "https") or not host
                or parsed.username is not None or parsed.port == 0):
            raise ManifestFormatError()
        if ":" not in host:
            labels = host.removesuffix(".").encode("idna").decode("ascii").split(".")
            if any(not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?", label)
                   for label in labels):
                raise ManifestFormatError()
    except ValueError:
        raise ManifestFormatError() from None


class _HTTPRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch(url, timeout):
    request = Request(url, headers={
        "User-Agent": f"ai-periph-monitor/{app_version.VERSION}",
        "Accept": "application/json",
    })
    with build_opener(_HTTPRedirects()).open(request, timeout=timeout) as response:
        return response.read(MAX_MANIFEST_BYTES + 1)


def _validate_info(data, version_key):
    if not isinstance(data, dict) or not isinstance(data.get("app_notes", ""), str):
        raise ManifestFormatError()
    parse_semver(data.get(version_key))
    _validate_url(data.get("download_url"))


def fetch_version_manifest(*, manifest_url=VERSION_MANIFEST_URL, timeout=8.0,
                           fetcher=None) -> dict:
    """An injected fetcher(url, timeout) returns raw response bytes."""
    _validate_url(manifest_url)
    try:
        raw = (_fetch if fetcher is None else fetcher)(manifest_url, timeout)
    except ManifestFormatError:
        raise
    except HTTPError as error:
        error.close()
        raise ManifestNetworkError() from None
    except Exception:
        raise ManifestNetworkError() from None
    try:
        if not isinstance(raw, bytes) or len(raw) > MAX_MANIFEST_BYTES:
            raise ManifestFormatError()
        data = json.loads(raw.decode("utf-8"))
        _validate_info(data, "app_version")
        data.setdefault("app_notes", "")
        return data
    except (ValueError, RecursionError):
        raise ManifestFormatError() from None


def state_file_path(state_dir=None) -> Path:
    if state_dir is not None:
        return Path(state_dir) / "update_state.json"
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Programs"
    else:
        base = Path.home() / ".local" / "share"
    return base / "DeviceBatteryViewer" / "update_state.json"


def _load(state_dir):
    try:
        data = json.loads(state_file_path(state_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError, RuntimeError):
        return {}


def _save(state_dir, state):
    temp = None
    try:
        path = state_file_path(state_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         delete=False) as stream:
            temp = Path(stream.name)
            json.dump(state, stream)
        os.replace(temp, path)
    except (OSError, ValueError, RuntimeError):
        # A read-only profile must not invalidate a successful manual check.
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def get_cached_update_info(*, state_dir=None) -> dict | None:
    state = _load(state_dir)
    try:
        _validate_info(state, "latest_version")
    except ValueError:
        return None
    return state


def _current(version):
    return app_version.VERSION if version is None else version


def has_update_badge(*, current_version=None, state_dir=None) -> bool:
    info = get_cached_update_info(state_dir=state_dir)
    try:
        return info is not None and is_newer_version(info["latest_version"], _current(current_version))
    except ValueError:
        return False


def check_for_updates(*, current_version=None, manifest_url=VERSION_MANIFEST_URL,
                      state_dir=None, timeout=8.0, fetcher=None, now=None) -> dict:
    current = _current(current_version)
    failure = {"ok": False, "has_update": False, "current_version": current}
    try:
        data = fetch_version_manifest(manifest_url=manifest_url, timeout=timeout, fetcher=fetcher)
        latest = data["app_version"]
        newer = is_newer_version(latest, current)
    except ManifestNetworkError:
        return {**failure, "status": "network_error", "error": "检查更新失败，请检查网络连接"}
    except ValueError:
        return {**failure, "status": "format_error", "error": "版本信息格式无效"}

    info = {"latest_version": latest, "app_notes": data["app_notes"],
            "download_url": data["download_url"]}
    with _state_lock:
        _save(state_dir, {**info, "last_checked_at": time.time() if now is None else now})
    return {**info, "current_version": current, "ok": True, "has_update": newer,
            "status": "update_available" if newer else "up_to_date",
            "message": f"发现新版本 v{latest.lstrip('vV')}" if newer else "当前已是最新版本"}


def silent_check_for_updates(*, current_version=None, manifest_url=VERSION_MANIFEST_URL,
                             state_dir=None, timeout=5.0, fetcher=None, now=None) -> dict:
    result = {"checked": False, "skipped": True, "show_badge": False, "popup": False}
    try:
        now = time.time() if now is None else now
        with _state_lock:
            state = _load(state_dir)
            result["show_badge"] = has_update_badge(current_version=current_version, state_dir=state_dir)
            last = state.get("last_checked_at")
            if (type(last) in (int, float) and 0 <= last <= now and math.isfinite(last)
                    and now - last < SILENT_CHECK_INTERVAL_SECONDS):
                return result
            # Reserve the interval even when this request subsequently fails.
            _save(state_dir, {**state, "last_checked_at": now})
        result.update(checked=True, skipped=False, ok=False)
        check = check_for_updates(current_version=current_version, manifest_url=manifest_url,
                                  state_dir=state_dir, timeout=timeout, fetcher=fetcher, now=now)
        if check["ok"]:
            result.update(ok=True, show_badge=check["has_update"])
    except Exception:
        result["ok"] = False
    return result


def open_download_page(download_url: str) -> bool:
    try:
        _validate_url(download_url)
        return bool(webbrowser.open(download_url))
    except Exception:
        return False
