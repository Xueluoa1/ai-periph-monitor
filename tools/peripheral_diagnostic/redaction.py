"""Shared, platform-independent report privacy filters."""
import getpass
import hashlib
import re
from typing import Iterable


def hash_identifier(value: str, prefix: str = "sha256") -> str:
    return f"{prefix}:{hashlib.sha256(value.encode()).hexdigest()[:16]}" if value else ""


def redact_username(text: str, extra_usernames: Iterable[str] = ()) -> str:
    if not text:
        return text
    names = list(extra_usernames)
    try:
        names.append(getpass.getuser())
    except Exception:
        pass
    text = re.sub(r'(?i)([\\/]Users[\\/])[^\\/\r\n"<>]+', r'\1<USER>', text)
    for name in sorted(filter(None, names), key=len, reverse=True):
        pattern = r"<USER>|[\\/]Users[\\/]|(" + re.escape(name) + ")"
        text = re.sub(pattern, lambda m: "<USER>" if m[1] else m[0], text, flags=re.I)
    return text


_MAC = re.compile(r'(?i)(?:[a-f0-9]{2}[:-]){5}[a-f0-9]{2}|(?<=DEV_)[a-f0-9]{12}')


def mac_hash(value):
    match = _MAC.search(value)
    raw = match.group() if match else value
    return hash_identifier(raw.replace(':', '').replace('-', '').upper(), 'mac_sha256')


def redact_bluetooth_macs(text: str) -> str:
    return _MAC.sub(lambda m: mac_hash(m.group()), text)


def redact_paths(text: str) -> str:
    return re.sub(r'(?i)(?:[a-z]:[\\/]|\\\\|/(?:users|home)/)[^\r\n"<>|]*', '<PATH>', text)


def redact_secrets(text: str) -> str:
    return re.sub(r"""(?ix)
        [\w.+%-]+@[\w.-]+ | gh[pousr]_[\w-]+ | github_pat_[\w-]+ |
        bearer\s+[^\s,;"]+ |
        (?:token|password|secret|account|api_key)["']?\s*[:=]\s*
        (?:"[^"]*"|'[^']*'|[^\s,;]+)
    """, '<REDACTED>', text)


def _sweepable_serial(value: str) -> bool:
    s = value.strip()
    if len(s) < 5:
        return False
    # Cheap USB/HID firmwares often put placeholder firmware versions like "1.0" or "1.0.0" in iSerialNumber.
    if re.fullmatch(r'\d+(?:\.\d+)+', s):
        return False
    return True


def redact_text(text: str, *, extra_usernames=(), extra_serials=()) -> str:
    text = redact_secrets(redact_paths(text))
    text = redact_bluetooth_macs(text)
    text = re.sub(r'(?i)\b(?:serial(?:_number)?|s/n)\s*[:=]\s*([^\s,;]+)',
                  lambda m: hash_identifier(m[1]), text)
    for serial in sorted({str(s) for s in extra_serials if s and _sweepable_serial(str(s))}, key=len, reverse=True):
        pattern = r'(?<![A-Za-z0-9_.])' + re.escape(serial) + r'(?![A-Za-z0-9_.])'
        text = re.sub(pattern, hash_identifier(serial), text, flags=re.I)
    return redact_username(text, extra_usernames)


_SAFE_METADATA_FIELDS = frozenset(('app_version', 'device_library_version', 'schema_version', 'generated_at'))


def redact_data(obj, *, extra_usernames=(), extra_serials=()):
    names = tuple(extra_usernames)
    serials = {str(s) for s in extra_serials if s and _sweepable_serial(str(s))}

    def gather(item):
        if isinstance(item, dict):
            for key, value in item.items():
                if str(key).lower() in ('serial', 'serial_number') and value and _sweepable_serial(str(value)):
                    serials.add(str(value))
                gather(value)
        elif isinstance(item, (list, tuple)):
            for value in item:
                gather(value)

    def clean(value):
        return redact_text(value, extra_usernames=names, extra_serials=serials)

    def visit(item):
        if isinstance(item, dict):
            result = {}
            for key, value in item.items():
                field = str(key).lower()
                if field in _SAFE_METADATA_FIELDS and isinstance(value, (str, int, float)):
                    result[field] = value
                elif field in ('serial_hash', 'bluetooth_mac_hash') and re.fullmatch(
                        r'(?:mac_)?sha256:[a-f0-9]{16}', str(value)):
                    result[field] = value
                elif field in ('serial', 'serial_number'):
                    result['serial_hash'] = hash_identifier(str(value or ''))
                elif field in ('mac', 'bluetooth_mac'):
                    result['bluetooth_mac_hash'] = mac_hash(str(value or ''))
                elif field == 'instance_id':
                    result[field] = hash_identifier(str(value or ''))
                elif field == 'path' or field.endswith('_path'):
                    result[field] = '<PATH>'
                elif field in ('username', 'user', 'email', 'account', 'authorization', 'api_key') or field.endswith(('token', 'password', 'secret')):
                    result[field] = '<REDACTED>'
                else:
                    safe_key = str(key) if re.fullmatch('[a-z_]+', str(key)) else clean(str(key))
                    result[safe_key] = visit(value)
            return result
        if isinstance(item, (list, tuple)):
            return [visit(v) for v in item]
        if isinstance(item, (bytes, bytearray)):
            return item.hex(' ')
        return clean(item) if isinstance(item, str) else item

    gather(obj)
    return visit(obj)


def extract_mi_col(path: str) -> tuple[str, str]:
    m_mi = re.search(r"mi_([0-9a-fA-F]{2})", path, re.IGNORECASE)
    m_col = re.search(r"col([0-9a-fA-F]{2})", path, re.IGNORECASE)
    return (m_mi.group(1).lower() if m_mi else "", m_col.group(1).lower() if m_col else "")
