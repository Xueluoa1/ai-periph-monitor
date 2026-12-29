"""Validate app/devices.json and generate ready-to-upload R2 JSON artifacts."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import app_version
import device_library as dl
import update_checker as uc

R2_LIBRARY_URL_PREFIX = "https://dl.xueluo.online/dl/"
DEFAULT_DOWNLOAD_URL = "https://xueluo.online/dl/monitor"
DEFAULT_OUTPUT_DIR = ROOT / "r2-release"


def build_release(
    *,
    devices_path: Path = APP_DIR / "devices.json",
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    app_ver: str | None = None,
    app_notes: str = "",
    download_url: str = DEFAULT_DOWNLOAD_URL,
) -> tuple[Path, Path, dict]:
    raw = devices_path.read_bytes()
    data = dl.validate_library_data(json.loads(raw.decode("utf-8")))
    ver = app_ver or app_version.VERSION
    uc.parse_semver(ver)
    compat = dl.inspect_hot_update_compatibility(data, current_app_version=ver)

    lib_version = data["library_version"]
    digest = hashlib.sha256(raw).hexdigest()
    lib_filename = f"devices-{lib_version}.json"
    manifest = {
        "app_version": ver,
        "app_notes": app_notes,
        "download_url": download_url,
        "library_version": lib_version,
        "library_url": f"{R2_LIBRARY_URL_PREFIX}{lib_filename}",
        "library_sha256": digest,
    }
    if "min_app_version" in data:
        manifest["min_app_version"] = data["min_app_version"]

    output_dir.mkdir(parents=True, exist_ok=True)
    lib_out = output_dir / lib_filename
    manifest_out = output_dir / "monitor-version.json"
    lib_out.write_bytes(raw)
    manifest_out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Sanity-check generated manifest with update_checker's own parser.
    uc.fetch_version_manifest(
        manifest_url=uc.VERSION_MANIFEST_URL,
        fetcher=lambda _url, _timeout: manifest_out.read_bytes(),
    )
    return lib_out, manifest_out, {"manifest": manifest, "compat": compat}


def main() -> int:
    parser = argparse.ArgumentParser(description="生成用于上传 R2 的设备库与版本清单 JSON")
    parser.add_argument("--devices", type=Path, default=APP_DIR / "devices.json", help="源 devices.json 路径")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT_DIR, help="输出目录（默认 r2-release/）")
    parser.add_argument("--app-version", default=None, help="覆盖 app_version（默认读取 app/app_version.py）")
    parser.add_argument("--app-notes", default="支持一键诊断导出、设备库热更新（免重启热重载）与程序更新提醒。", help="版本更新说明")
    parser.add_argument("--download-url", default=DEFAULT_DOWNLOAD_URL, help="官网下载入口")
    args = parser.parse_args()

    lib_out, manifest_out, info = build_release(
        devices_path=args.devices,
        output_dir=args.out,
        app_ver=args.app_version,
        app_notes=args.app_notes,
        download_url=args.download_url,
    )
    print(f"设备库文件: {lib_out}")
    print(f"版本清单:   {manifest_out}")
    print(f"SHA-256:    {info['manifest']['library_sha256']}")
    if info["compat"]["warning"]:
        print(f"兼容性提醒: {info['compat']['warning']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
