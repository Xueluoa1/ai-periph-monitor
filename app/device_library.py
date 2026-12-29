"""设备库 v1。仅缓存解析结果，文件替换后下一次读取立即可见。"""
from contextvars import ContextVar
from copy import deepcopy
from functools import lru_cache
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

if __package__:
    from . import app_version, update_checker
else:
    import app_version
    import update_checker

SUPPORTED_RECEIVER_PROTOCOLS = frozenset({
    'arctis7_steps', 'arctis_gamebuds', 'barracuda_x_voltage', 'betop_kp20', 'betop_kp_plain',
    'eightbitdo_bt', 'eightbitdo_pro3', 'flydigi_apex5', 'flydigi_vader5', 'gw_new', 'gw_old',
    'hitscan', 'hyperx2', 'hyperx3', 'hyperx_alpha2', 'keychron', 'nova5', 'nova7_percent',
    'nova7_steps', 'nzxt', 'rog_harpe2', 'rog_pelta', 'rog_scope_rx_tkl', 'sony_inzone',
    'steel_mouse', 'switch_pro_bt', 'vgn3_master',
})
SUPPORTED_PERIPHERAL_PROTOCOLS = frozenset({
    'ajazz', 'ajazz_ak820', 'akko', 'aula', 'dareu', 'darmoshark_m3pro', 'darmoshark_telink',
    'delux', 'delux_m618xsd', 'eweadn_s9', 'gamesir_g7', 'hecate', 'hecate_g4', 'hecate_g5',
    'hecate_g5_wireless', 'incott', 'lofree', 'machenike_m7', 'mchose_glw', 'mchose_headset',
    'mchose_keyboard', 'mchose_v3', 'ninjutso_sora', 'rapoo', 'rapoo_v2', 'rk',
    'sonix_keyboard', 'valkyrie_m3', 'weisheng_keyboard',
})

_DECODERS = {
    "receiver_catalog": SUPPORTED_RECEIVER_PROTOCOLS,
    "peripheral_catalog": SUPPORTED_PERIPHERAL_PROTOCOLS,
}

SCHEMA_VERSION = 1
VERSION_MANIFEST_URL = "https://dl.xueluo.online/dl/monitor-version.json"
MAX_LIBRARY_BYTES = 5 * 1024 * 1024
_ID_LISTS = ("vaxee_ids", "endgame_ids", "pulsar_ids")


def builtin_library_path():
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        path = Path(sys._MEIPASS) / "devices.json"
        if path.is_file():
            return path
    return Path(__file__).resolve().with_name("devices.json")


def user_library_path(user_dir=None):
    if user_dir is not None:
        return Path(user_dir) / "devices.json"
    if sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "Programs"
    else:
        root = Path.home() / ".local/share"
    return root / "DeviceBatteryViewer/devices.json"


def _text(row, key, empty=False):
    value = row.get(key)
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise ValueError(f"设备库字段 {key} 缺失或字符串无效")
    return value


def _list(row, key):
    value = row.get(key)
    if not isinstance(value, list):
        raise ValueError(f"设备库字段 {key} 必须为数组")
    return value


def _number(value, key, maximum=65535, minimum=0):
    if isinstance(value, str) and re.fullmatch(r"0[xX][0-9a-fA-F]{1,8}", value):
        value = int(value, 16)
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"设备库字段 {key} 必须为 {minimum} 到 {maximum} 的整数或十六进制值")
    return value


def _identity(row):
    if not isinstance(row, dict):
        raise ValueError("设备条目必须为对象")
    _text(row, "name")
    return _number(row.get("vid"), "vid"), _number(row.get("pid"), "pid")


def _protocol(row):
    if not isinstance(row, dict):
        raise ValueError("协议条目必须为对象")
    length = _number(row.get("length"), "length", 65535, 1)
    payload = [_number(v, "payload", 255) for v in _list(row, "payload")]
    if len(payload) >= length:
        raise ValueError("协议请求超出报文长度")
    spec = dict(name=_text(row, "name"), length=length, payload=payload)
    for key, low, high in (
        ("vid", 0, 65535), ("usage_page", 0, 65535), ("report_id", 0, 255),
        ("level_offset", 0, length - 1), ("wait_ms", 0, 10000),
        ("scale", 1, 255), ("level_min", 0, 255), ("retries", 1, 20),
    ):
        spec[key] = _number(row.get(key), key, high, low)
    for key, high in (("charging_offset", length - 1), ("voltage_offset", length - 2),
                      ("level_max", 255)):
        spec[key] = None if row.get(key) is None else _number(row[key], key, high)
    if spec["level_max"] is not None and spec["level_max"] < spec["level_min"]:
        raise ValueError("协议电量范围无效")
    for key in ("charging_nonzero", "voltage_be"):
        if type(row.get(key)) is not bool:
            raise ValueError(f"协议字段 {key} 必须为布尔值")
        spec[key] = row[key]
    if row.get("mode") not in ("", "feature", "output"):
        raise ValueError("协议 mode 无效")
    spec["mode"] = row["mode"]
    spec["notes"] = _text(row, "notes", empty=True)
    pairs = []
    for pair in _list(row, "expect"):
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("协议 expect 必须包含下标和字节值")
        pairs.append((_number(pair[0], "expect", length - 1), _number(pair[1], "expect", 255)))
    spec["expect"] = tuple(pairs)
    return spec


def get_builtin_protocol_dicts(library=None):
    data = load_library() if library is None else library
    return [_protocol(row) for row in _list(data, "builtin_protocols")]


def _minimum_version(data):
    if "min_app_version" not in data:
        return ""
    version = _text(data, "min_app_version")
    try:
        update_checker.parse_semver(version)
    except ValueError:
        raise ValueError("min_app_version 必须为有效的语义版本号") from None
    return version


def _supported(row, key):
    return not row.get("requires_app_update", False) and row["protocol"] in _DECODERS[key]


def inspect_hot_update_compatibility(data, *, manifest=None, current_app_version=None) -> dict:
    current = app_version.VERSION if current_app_version is None else current_app_version
    minimum = _minimum_version(data)
    required = _minimum_version(manifest or {})
    if required and (not minimum or update_checker.is_newer_version(required, minimum)):
        minimum = required
    blocked = bool(minimum and update_checker.is_newer_version(minimum, current))
    unsupported = [
        dict(name=row["name"], protocol=row["protocol"], reason="复杂私有协议需升级主程序")
        for key in _DECODERS for row in data.get(key, []) if not _supported(row, key)
    ]
    warning = ""
    if blocked:
        warning = (f"此设备库包含需要新版主程序（v{minimum.removeprefix('v')}）支持的复杂私有协议，"
                   "无法通过当前版本热更新直接添加，请点击「检查更新」升级主程序")
    elif unsupported:
        names = "、".join(item["name"] for item in unsupported[:3])
        if len(unsupported) > 3:
            names += f"等 {len(unsupported)} 款"
        warning = (f"部分设备（{names}）使用复杂私有协议，无法通过设备库热更新直接添加，"
                   "请点击「检查更新」升级新版主程序")
    return dict(compatible=not blocked and not unsupported, blocked=blocked,
                requires_app_update=bool(blocked or unsupported), min_app_version=minimum,
                unsupported_devices=unsupported, warning=warning)


def _catalog(data, key, only_supported=False):
    result = {}
    seen = set()
    for row in _list(data, key):
        identity = _identity(row)
        if identity in seen:
            raise ValueError(f"{key} 中存在重复的 VID/PID")
        seen.add(identity)
        if key in _DECODERS:
            if type(row.get("requires_app_update", False)) is not bool:
                raise ValueError("requires_app_update 必须为布尔值")
            if only_supported and not _supported(row, key):
                continue
        name = row["name"]
        result[identity] = name if key == "page_models" else (name, _text(row, "protocol"))
    return result


def get_receiver_catalog(library=None, *, only_supported=False):
    return _catalog(load_library() if library is None else library, "receiver_catalog", only_supported)


def get_peripheral_catalog(library=None, *, only_supported=False):
    return _catalog(load_library() if library is None else library, "peripheral_catalog", only_supported)


def get_wireless_models(library=None):
    data = load_library() if library is None else library
    models = data.get("wireless_models")
    if not isinstance(models, dict):
        raise ValueError("wireless_models 必须为对象")
    result = {"page_models": _catalog(models, "page_models")}
    for key in _ID_LISTS:
        result[key] = {_number(v, key) for v in _list(models, key)}
    return result


def validate_library_data(data):
    if not isinstance(data, dict):
        raise ValueError("设备库必须为对象")
    if type(data.get("schema_version")) is not int or data["schema_version"] != SCHEMA_VERSION:
        raise ValueError("设备库格式或 schema_version 不受支持")
    _minimum_version(data)
    _text(data, "library_version")
    if "updated_at" in data:
        _text(data, "updated_at")
    get_builtin_protocol_dicts(data)
    get_receiver_catalog(data)
    get_peripheral_catalog(data)
    get_wireless_models(data)
    return data


def _json(raw):
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ValueError("无法解析 UTF-8 JSON 数据") from None


@lru_cache(maxsize=2)
def _parse(raw):
    return validate_library_data(_json(raw))


def _bounded(stream):
    raw = stream.read(MAX_LIBRARY_BYTES + 1)
    if len(raw) > MAX_LIBRARY_BYTES:
        raise ValueError("设备库文件超过大小限制")
    return raw


def _read(path):
    with path.open("rb") as stream:
        return deepcopy(_parse(_bounded(stream)))


# 各协议模块在回调中再次调用 load_library，共用本次已校验的快照。
_reload_snapshot = ContextVar("reload_snapshot", default=None)


def _candidate(user_dir, builtin_path, current_app_version):
    reason = ""
    try:
        data = _read(user_library_path(user_dir))
    except FileNotFoundError:
        pass
    except (ValueError, OSError, RecursionError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "用户设备库读取失败"
        logging.getLogger(__name__).warning("已回退到内置设备库，%s", reason)
    else:
        return dict(data, source="user", fallback_reason=""), inspect_hot_update_compatibility(
            data, current_app_version=current_app_version)
    data = _read(Path(builtin_path) if builtin_path is not None else builtin_library_path())
    return dict(data, source="builtin_fallback" if reason else "builtin", fallback_reason=reason), None


def load_library(*, user_dir=None, builtin_path=None, current_app_version=None):
    snapshot = _reload_snapshot.get()
    if snapshot and snapshot[0] == user_dir and builtin_path is None and current_app_version is None:
        return deepcopy(snapshot[1])
    data, compat = _candidate(user_dir, builtin_path, current_app_version)
    if compat and compat["blocked"]:
        logging.getLogger(__name__).warning("已回退到内置设备库，%s", compat["warning"])
        builtin = _read(Path(builtin_path) if builtin_path is not None else builtin_library_path())
        return dict(builtin, source="builtin_fallback", fallback_reason=compat["warning"],
                    requires_app_update=True, min_app_version=compat["min_app_version"])
    return data


def get_library_version(user_dir=None):
    return load_library(user_dir=user_dir)["library_version"]


def library_signature(user_dir=None) -> tuple:
    try:
        stat = user_library_path(user_dir).stat()
    except OSError:
        return False, 0, 0
    return True, stat.st_mtime_ns, stat.st_size


def reload_runtime_tables(user_dir=None, current_app_version=None) -> dict:
    _parse.cache_clear()
    data, compat = _candidate(user_dir, None, current_app_version)
    if compat and compat["blocked"]:
        logging.getLogger(__name__).warning("已保留当前设备库，%s", compat["warning"])
        return dict(reloaded=[], library_version=data["library_version"], **compat)
    if compat is None:
        compat = inspect_hot_update_compatibility(data, current_app_version=current_app_version)
    reloaded = []
    token = _reload_snapshot.set((user_dir, data))
    try:
        for name in ("battery", "receiver_battery", "peripheral_protocols", "wireless_battery"):
            reload_table = getattr(sys.modules.get(name), "reload_from_library", None)
            if reload_table is not None:
                reload_table(user_dir=user_dir)
                reloaded.append(name)
    finally:
        _reload_snapshot.reset(token)
    return dict(reloaded=reloaded, blocked=False, library_version=data["library_version"],
                warning=compat["warning"], unsupported_devices=compat["unsupported_devices"])


def get_library_status(user_dir=None, current_app_version=None):
    data = load_library(user_dir=user_dir, current_app_version=current_app_version)
    compat = inspect_hot_update_compatibility(data, current_app_version=current_app_version)
    if data["source"] == "builtin_fallback" and data.get("requires_app_update"):
        compat.update(requires_app_update=True, warning=data["fallback_reason"])
    count = sum(len(data[k]) for k in ("builtin_protocols", "receiver_catalog", "peripheral_catalog"))
    count += sum(map(len, get_wireless_models(data).values()))
    return dict(library_version=data["library_version"], updated_at=data.get("updated_at", ""),
                source=data["source"], device_count=count, fallback_reason=data["fallback_reason"],
                requires_app_update=compat["requires_app_update"],
                unsupported_devices=compat["unsupported_devices"], warning=compat["warning"],
                user_path=str(user_library_path(user_dir)))


def _check_url(url):
    try:
        parts = urlsplit(url)
        if parts.port == 0:
            raise ValueError
    except ValueError:
        raise ValueError("设备库地址格式无效") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("设备库地址仅支持 HTTP 或 HTTPS")


class _Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch(url, timeout, fetcher):
    _check_url(url)
    if fetcher is None:
        request = Request(url, headers={
            "User-Agent": f"ai-periph-monitor/{app_version.VERSION}",
            "Accept": "application/json",
        })
        try:
            response = build_opener(_Redirect()).open(request, timeout=timeout)
        except HTTPError as exc:
            exc.close()
            raise ValueError(f"设备库下载失败（HTTP {exc.code}）") from None
        with response:
            return _bounded(response)
    raw = fetcher(url, timeout)
    if not isinstance(raw, bytes) or len(raw) > MAX_LIBRARY_BYTES:
        raise ValueError("下载数据无效或超过大小限制")
    return raw


def _install(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with temp:
            temp.write(raw)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def update_device_library(*, manifest_url=VERSION_MANIFEST_URL, user_dir=None, timeout=10.0,
                          fetcher=None, current_app_version=None):
    """同步更新，UI 可在工作线程调用。fetcher(url, timeout) 应返回 bytes。"""
    error = "下载设备库失败，请检查网络或清单地址"
    try:
        manifest = _json(_fetch(manifest_url, timeout, fetcher))
        if not isinstance(manifest, dict):
            raise ValueError("设备库清单必须为对象")
        _minimum_version(manifest)
        version = _text(manifest, "library_version")
        url = _text(manifest, "library_url")
        digest = _text(manifest, "library_sha256")
        if not re.fullmatch("[a-fA-F0-9]{64}", digest):
            raise ValueError("清单中的 SHA-256 格式无效")
        raw = _fetch(url, timeout, fetcher)
        if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), digest.lower()):
            raise ValueError("设备库校验失败（SHA-256 不匹配）")
        data = _parse(raw)
        if data["library_version"] != version:
            raise ValueError("设备库版本与清单不一致")
        compat = inspect_hot_update_compatibility(
            data, manifest=manifest, current_app_version=current_app_version)
        if compat["blocked"]:
            return dict(ok=False, requires_app_update=True, min_app_version=compat["min_app_version"],
                        error=compat["warning"] + "，已保留原有设备库")
        error = "设备库写入失败，请检查目录权限"
        path = user_library_path(user_dir)
        previous = load_library(user_dir=user_dir, current_app_version=current_app_version)
        changed = previous["source"] != "user" or path.read_bytes() != raw
        reloaded = []
        warning = compat["warning"]
        message = "设备库已是最新版"
        if changed:
            _install(path, raw)
            try:
                reload_result = reload_runtime_tables(user_dir=user_dir, current_app_version=current_app_version)
                if reload_result["blocked"]:
                    return dict(reload_result, ok=False, error=reload_result["warning"])
                reloaded = reload_result["reloaded"]
            except Exception:
                return dict(ok=False, error="已写入新版设备库，但热重载失败，请重启程序")
            message = (f"设备库已更新至 {version} 并已热重载生效；{warning}" if warning else
                       f"设备库已更新至 {version}，已热重载生效（无需重启）")
        return dict(ok=True, updated=changed, library_version=version, reloaded=reloaded,
                    requires_app_update=compat["requires_app_update"],
                    unsupported_devices=compat["unsupported_devices"], warning=warning,
                    previous_version=previous["library_version"], updated_at=data.get("updated_at", ""),
                    message=message)
    except ValueError as exc:
        error = str(exc)
    except Exception:
        # 网络及文件异常可能携带地址、令牌或本地路径。
        pass
    return dict(ok=False, error=error + "，已保留原有设备库")
