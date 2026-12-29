# -*- coding: utf-8 -*-
"""installer.py —— Windows 本地一键安装 / 卸载管理器（纯标准库 + ctypes）

功能：
  1. 将程序部署到 Windows 标准用户程序目录：%LOCALAPPDATA%\\Programs\\DeviceBatteryViewer
  2. 生成专属高清图标 app_icon.ico
  3. 创建「桌面快捷方式」（无线外设电量监视器.lnk）與「开始菜单快捷方式」
  4. 配置「开机自启」（启动文件夹快捷方式，Windows 任务管理器可见可控）
  5. 注册到 Windows「设置 -> 应用 -> 已安装的应用」（支持从系统设置中直接卸载）
  6. 安装后自动启动托盘常驻、任务栏直接显示电量数字与桌面固定挂件
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import ctypes
from ctypes import wintypes
import errno
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import winreg

import tray_common as tc
from xingxu_bridge import FILENAME as BRIDGE_FILENAME
import win_icon
import win_shell
from app_version import VERSION as DISPLAY_VERSION

APP_ID = "DeviceBatteryViewer"
DISPLAY_NAME = "无线外设电量监视器"
PUBLISHER = "雪落a"
SHORTCUT_NAME = "无线外设电量监视器.lnk"
UNINSTALL_REG_KEY = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_ID}"

SOURCE_ASSET_FILES = ("app_icon.ico", "app_icon.png", "THIRD_PARTY_NOTICES.txt", "devices.json")
SOURCE_ASSET_DIRS = ("brand_assets", "fonts")

OPTIONAL_FILES = [
    "protocols_user.json",
    "tray_config.json",
    "README.md",
    "PROMPT.md",
]


def source_install_files(source_dir: str) -> list[Path]:
    """Include every runtime module as the application gains new adapters."""
    source = Path(source_dir)
    modules = sorted(path for path in source.glob("*.py")
                     if not path.name.startswith(("verify_", "build_", "qa_", "test_")))
    assets = [source / name for name in SOURCE_ASSET_FILES]
    required = assets + [source / name for name in SOURCE_ASSET_DIRS]
    for path in required:
        if not path.exists():
            raise FileNotFoundError(f"安装资源缺失：{path}")
    return modules + assets + [source / name for name in OPTIONAL_FILES
                              if (source / name).is_file()]


def copy_source_distribution(source_dir: str, destination_dir: str) -> list[str]:
    """Copy runtime code and its assets without touching Windows integration."""
    files = source_install_files(source_dir)
    redaction = Path(source_dir).parent / "tools" / "peripheral_diagnostic" / "redaction.py"
    if redaction.is_file():
        files = [path for path in files if path.name != redaction.name] + [redaction]
    copied = []
    for path in files:
        destination = Path(destination_dir) / path.name
        if path.name in USER_FILES and destination.exists():
            continue
        shutil.copy2(path, destination)
        copied.append(path.name)
    for name in SOURCE_ASSET_DIRS:
        shutil.copytree(Path(source_dir) / name, Path(destination_dir) / name,
                        dirs_exist_ok=True)
        copied.extend(str(p.relative_to(source_dir)) for p in (Path(source_dir) / name).rglob('*') if p.is_file())
    return copied


def install_dir() -> str:
    local_appdata = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
    return os.path.join(local_appdata, "Programs", APP_ID)


def desktop_shortcut_path() -> str:
    return os.path.join(win_shell.desktop_dir(), SHORTCUT_NAME)


def start_menu_shortcut_path() -> str:
    return os.path.join(win_shell.programs_dir(), SHORTCUT_NAME)


def ensure_app_icon(target_dir: str) -> str:
    """在安装目录生成应用图标 app_icon.ico。"""
    os.makedirs(target_dir, exist_ok=True)
    ico_path = os.path.join(target_dir, "app_icon.ico")
    from ui_theme import asset_path
    source = str(asset_path("app_icon.ico"))
    if os.path.normcase(os.path.abspath(source)) != os.path.normcase(os.path.abspath(ico_path)):
        shutil.copy2(source, ico_path)
    return ico_path


def is_installed() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_KEY, 0, winreg.KEY_READ):
            return True
    except OSError:
        return os.path.isfile(os.path.join(install_dir(), "my_devices.py"))


USER_FILES = {"tray_config.json", "protocols_user.json", "devices.json"}


def stop_background_apps():
    """Acquire process handles before the windows disappear during shutdown."""
    wait = tc.KERNEL32.WaitForSingleObject
    wait.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    wait.restype = wintypes.DWORD
    with ExitStack() as handles:
        processes = []
        for hwnd in (tc.tray_hwnd(), tc.widget_hwnd()):
            pid = wintypes.DWORD()
            if hwnd and tc.USER32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) and pid.value != os.getpid():
                handle = tc.KERNEL32.OpenProcess(0x00100000, False, pid.value)  # SYNCHRONIZE
                if handle:
                    handles.callback(tc.KERNEL32.CloseHandle, handle)
                    processes.append(handle)
                elif ctypes.get_last_error() != 87:  # ERROR_INVALID_PARAMETER: already exited
                    raise ctypes.WinError(ctypes.get_last_error())
        tc.post_to_tray(tc.MSG_QUIT)
        tc.stop_widget_app()
        deadline = time.monotonic() + 5
        for handle in processes:
            result = wait(handle, max(0, int((deadline - time.monotonic()) * 1000)))
            if result == 0xFFFFFFFF:
                raise ctypes.WinError(ctypes.get_last_error())
            if result:
                raise TimeoutError("托盘或挂件仍在退出，请稍后重试。")
        if tc.is_tray_running() or tc.is_widget_running():
            raise RuntimeError("仍有托盘或挂件在运行，请关闭后重试。")


def installed_files(directory):
    """Read ownership only for the standard install, including pre-manifest upgrades."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_KEY) as key:
            location = Path(winreg.QueryValueEx(key, 'InstallLocation')[0])
            if location != directory:
                return set()
            try:
                entries, kind = winreg.QueryValueEx(key, 'InstalledFiles')
                if kind != winreg.REG_MULTI_SZ:
                    raise ValueError("安装文件清单格式错误")
                return set(entries)
            except FileNotFoundError:
                cmd = winreg.QueryValueEx(key, 'UninstallString')[0]
    except FileNotFoundError:
        return set()
    owned = {'app_icon.ico'}
    exe = re.fullmatch(r'"([^"]+\.exe)" --uninstall', cmd, re.I)
    if exe and Path(exe[1]).parent == directory:
        owned.add(Path(exe[1]).name)
    elif f'"{directory / "installer.py"}" --uninstall' in cmd:
        # v1.0.2 did not record its source files. Limit migration to its shipped modules.
        modules = """ajazz_ak820 am_battery am_controls am_dpi app atk_r1_nk barracuda_x battery
            brand_icons bt_battery control_models darkrim_proto darmoshark_m3pro darmoshark_telink
            delux_m618xsd desktop_widget device_io device_visibility dpi_adapters dpi_extended
            dpi_hecate dpi_more dpi_pulsar eweadn_s9 extended_controls extended_lighting gamesir_g7
            gravastar_k1 hid_win incott_receiver input_test installer jbl_smart_tx launcher_main
            log_devices_20261122 machenike_m7 mchose_glw mchose_headset mchose_keyboard mchose_v3_battery
            mouse_controls mouse_settings my_devices peripheral_controls peripheral_protocols razer_controls
            receiver_battery rog_dpi_models shared_readings sony_inzone_battery system_battery_evidence
            tray_app tray_common tray_font tray_hover tray_merge tray_pixels tray_styles ui_am_controls
            ui_cards ui_connection ui_device_list ui_device_manager ui_device_selection ui_extended_controls
            ui_k1_controls ui_mouse_pages ui_peripheral_controls ui_setting_fields ui_switch_pixels
            ui_theme ui_tray_style ui_widget_size vendor_controls vxe_r1_pro_max weisheng_keyboard
            widget_size win_icon win_link win_shell win_toast wireless_battery xiaomi_mouse2 xinput_battery"""
        owned.update(name+'.py' for name in modules.split())
        owned.update(SOURCE_ASSET_FILES)
        from ui_theme import asset_path
        for name in SOURCE_ASSET_DIRS:
            resources = asset_path(name)
            owned.update(str(Path(name) / p.relative_to(resources))
                         for p in resources.rglob('*') if p.is_file())
    return owned


def defer_exe_removal(exe):
    """The one-file bootloader can retain the image after its Python child exits."""
    script = r"""
$ErrorActionPreference = 'Stop'
$exe = $env:DBV_UNINSTALL_EXE
$dir = Join-Path $env:LOCALAPPDATA 'Programs\DeviceBatteryViewer'
if ([IO.Path]::GetDirectoryName($exe) -ne $dir) { exit 1 }
try {
    Wait-Process -Id ([int]$env:DBV_UNINSTALL_PID) -ErrorAction SilentlyContinue
} catch [System.InvalidOperationException] {
    # The parent exited between PID lookup and opening its process handle.
}
for ($i = 0; $i -lt 80; $i++) {
    if (!(Test-Path -LiteralPath $exe)) { exit 0 }
    foreach ($p in @((Split-Path -Parent $dir), $dir, $exe)) {
        if ((Get-Item -LiteralPath $p).Attributes -band [IO.FileAttributes]::ReparsePoint) { exit 1 }
    }
    try {
        $stream = [IO.File]::OpenRead($exe)
        try {
            $sha = [Security.Cryptography.SHA256]::Create()
            try { $hash = [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '') }
            finally { $sha.Dispose() }
        } finally { $stream.Dispose() }
        if ($hash -ne $env:DBV_UNINSTALL_HASH) { exit 1 }
        Remove-Item -LiteralPath $exe -ErrorAction Stop
        exit 0
    }
    catch [System.IO.IOException] { Start-Sleep -Milliseconds 250 }
    catch [System.UnauthorizedAccessException] { Start-Sleep -Milliseconds 250 }
}
exit 1
"""
    import hashlib
    with exe.open('rb') as src:
        digest = hashlib.file_digest(src, 'sha256').hexdigest()
    shell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    return subprocess.Popen([str(shell), '-NoProfile', '-NonInteractive', '-Command', script],
                            cwd=os.environ['SystemRoot'], creationflags=subprocess.CREATE_NO_WINDOW,
                            env=dict(tc.clean_subprocess_env(), DBV_UNINSTALL_EXE=str(exe),
                                     DBV_UNINSTALL_PID=str(os.getpid()), DBV_UNINSTALL_HASH=digest))


def remove_installed_files(directory, names):
    if directory != Path(install_dir()) or directory.resolve() != directory:
        raise ValueError("安装目录已重定向，无法安全清理")
    files = set()
    for name in names:
        rel = Path(name)
        if (rel.anchor or '..' in rel.parts or ':' in name or not rel.parts
                or rel.name.lower() in USER_FILES):
            continue
        if len(rel.parts) == 1:
            if rel.suffix.lower() not in {'.py', '.exe'} and name not in (*SOURCE_ASSET_FILES, *OPTIONAL_FILES, BRIDGE_FILENAME):
                continue
        elif rel.parts[0] not in SOURCE_ASSET_DIRS:
            continue
        path = directory / rel
        files.add(path)
        if rel.suffix == '.py':
            files.update((directory / '__pycache__').glob(rel.stem+'.*.pyc'))
    directories = set()
    own_exe = Path(sys.executable) if tc.is_frozen() else None
    deferred = None
    for path in sorted(files):
        if path.resolve() != path or not path.is_file():
            continue
        if path == own_exe:
            deferred = path
        else:
            # The outer one-file loader can briefly retain the image after its worker exits.
            deadline = time.monotonic() + 3
            while True:
                try:
                    path.unlink(missing_ok=True)
                    break
                except PermissionError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(.1)
        directories.update(p for p in path.parents if p.is_relative_to(directory) and p != directory)
    for path in sorted(directories, key=lambda p: len(p.parts), reverse=True):
        try:
            path.rmdir()
        except OSError as exc:
            if exc.errno not in (errno.ENOTEMPTY, errno.ENOENT):
                raise
    if deferred:
        defer_exe_removal(deferred)
    return bool(deferred)


def install_to_windows(in_place: bool = False, start_now: bool = True) -> dict:
    """执行安装流程，返回安装结果详情字典。"""
    src_dir = tc.BASE_DIR
    dst_dir = src_dir if in_place else install_dir()
    os.makedirs(dst_dir, exist_ok=True)

    # 先停止可能正在运行的旧托盘与桌面挂件，并等待其完全释放单实例锁
    stop_background_apps()

    copied = []
    if tc.is_frozen():
        exe_name = os.path.basename(sys.executable)
        dst_exe = os.path.join(dst_dir, exe_name)
        if os.path.normcase(os.path.abspath(sys.executable)) != os.path.normcase(os.path.abspath(dst_exe)):
            try:
                shutil.copy2(sys.executable, dst_exe)
                copied.append(exe_name)
            except OSError as exc:
                raise OSError(f"无法复制程序到安装目录 {dst_exe}，安装未完成") from exc
        for fname in OPTIONAL_FILES:
            sp = os.path.join(src_dir, fname)
            dp = os.path.join(dst_dir, fname)
            if os.path.isfile(sp) and os.path.normcase(os.path.abspath(sp)) != os.path.normcase(os.path.abspath(dp)):
                if fname in USER_FILES and os.path.exists(dp):
                    continue
                shutil.copy2(sp, dp)
                copied.append(fname)
        target_bin = dst_exe
        ui_args = "--ui"
        tray_args = "--tray"
        uninstall_cmd = f'"{dst_exe}" --uninstall'
        tray_launch_cmd = [dst_exe, "--tray"]
    else:
        if os.path.normcase(os.path.abspath(src_dir)) != os.path.normcase(os.path.abspath(dst_dir)):
            copied.extend(copy_source_distribution(src_dir, dst_dir))
        pyw = tc.pythonw_path()
        ui_script = os.path.join(dst_dir, "my_devices.py")
        tray_script = os.path.join(dst_dir, "tray_app.py")
        installer_script = os.path.join(dst_dir, "installer.py")
        target_bin = pyw
        ui_args = f'"{ui_script}"'
        tray_args = f'"{tray_script}"'
        uninstall_cmd = f'"{pyw}" "{installer_script}" --uninstall --gui'
        tray_launch_cmd = [pyw, tray_script]

    ico_path = ensure_app_icon(dst_dir)

    # 1. 桌面快捷方式
    desk_lnk = desktop_shortcut_path()
    desk_ok = win_shell.create_shortcut(
        desk_lnk, target_bin, arguments=ui_args, workdir=dst_dir,
        description=DISPLAY_NAME, icon=ico_path,
    )

    # 2. 开始菜单快捷方式
    menu_lnk = start_menu_shortcut_path()
    menu_ok = win_shell.create_shortcut(
        menu_lnk, target_bin, arguments=ui_args, workdir=dst_dir,
        description=DISPLAY_NAME, icon=ico_path,
    )

    # 3. 开机自启快捷方式
    boot_lnk = tc.startup_lnk()
    cfg = tc.load_config()
    want_boot = bool(cfg["autostart"])
    boot_ok = False
    if want_boot:
        boot_ok = win_shell.create_shortcut(
            boot_lnk, target_bin, arguments=tray_args, workdir=dst_dir,
            description="无线外设电量托盘与任务栏监视器", icon=ico_path)
        if boot_ok:
            tc._set_startup_approved(True)
            tc._clear_legacy_autostart()
    elif not tc.set_autostart(False):
        raise OSError("未能移除开机自启快捷方式")
    if not os.path.isfile(tc.CONFIG_PATH):
        cfg["autostart"] = boot_ok
        tc.save_config(cfg)

    # 4. 写入 Windows 已安装应用注册表（控制面板/系统设置可卸载）
    reg_ok = False
    owned = installed_files(Path(dst_dir)) if Path(dst_dir) == Path(install_dir()) else set()
    if not in_place:
        owned.update(set(copied) - USER_FILES)
        owned.add("app_icon.ico")
        if tc.is_frozen():
            owned.add(Path(target_bin).name)
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_KEY, 0,
                                winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, DISPLAY_NAME)
            winreg.SetValueEx(k, "DisplayIcon", 0, winreg.REG_SZ, ico_path)
            winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, DISPLAY_VERSION)
            winreg.SetValueEx(k, "Publisher", 0, winreg.REG_SZ, PUBLISHER)
            winreg.SetValueEx(k, "InstalledFiles", 0, winreg.REG_MULTI_SZ, sorted(owned))
            winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, dst_dir)
            winreg.SetValueEx(k, "UninstallString", 0, winreg.REG_SZ, uninstall_cmd)
            winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)
        reg_ok = True
    except OSError:
        pass

    # 5. 启动安装目录中的托盘与桌面挂件
    tray_started = False
    if start_now:
        try:
            subprocess.Popen(tray_launch_cmd, cwd=dst_dir,
                             env=tc.clean_subprocess_env(),
                             creationflags=0x00000008)
            tray_started = tc.wait_for_tray(5.0)
            tc.promote_tray_icons_to_taskbar(True)
        except Exception:
            pass

    return {
        "install_dir": dst_dir,
        "desktop_shortcut": desk_lnk if desk_ok else "",
        "start_menu_shortcut": menu_lnk if menu_ok else "",
        "autostart_shortcut": boot_lnk if boot_ok else "",
        "autostart_requested": want_boot,
        "registry_registered": reg_ok,
        "tray_started": tray_started,
    }


def uninstall_from_windows() -> dict:
    """从 Windows 卸载快捷方式、开机自启与注册表项。"""
    stop_background_apps()
    directory = Path(install_dir())
    owned = installed_files(directory)
    if not tc.set_autostart(False):
        raise OSError("未能移除开机自启快捷方式")

    desk_removed = win_shell.remove_shortcut(desktop_shortcut_path())
    menu_removed = win_shell.remove_shortcut(start_menu_shortcut_path())
    pending = remove_installed_files(directory, owned | {BRIDGE_FILENAME})

    reg_removed = False
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_KEY)
        reg_removed = True
    except FileNotFoundError:
        pass

    return {
        "desktop_removed": desk_removed,
        "start_menu_removed": menu_removed,
        "registry_removed": reg_removed,
        "pending_exe_removal": pending,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Windows 安装/卸载工具")
    parser.add_argument("--install", action="store_true", help="一键安装到 Windows")
    parser.add_argument("--in-place", action="store_true", help="使用当前目录原地注册安装")
    parser.add_argument("--uninstall", action="store_true", help="从 Windows 卸载")
    parser.add_argument("--gui", action="store_true", help="弹出图形提示框")
    parser.add_argument("--status", action="store_true", help="查看安装状态")
    args = parser.parse_args()

    if args.status:
        print("是否已安装到 Windows：", "是" if is_installed() else "否")
        print("标准安装目录：", install_dir())
        print("桌面快捷方式：", desktop_shortcut_path(),
              "(已存在)" if os.path.exists(desktop_shortcut_path()) else "(未创建)")
        print("开始菜单快捷方式：", start_menu_shortcut_path(),
              "(已存在)" if os.path.exists(start_menu_shortcut_path()) else "(未创建)")
        return 0

    if args.uninstall:
        res = uninstall_from_windows()
        msg = "卸载完成，已保留个人配置。"
        if res["pending_exe_removal"]:
            msg += "当前程序退出后将移除其 EXE。"
        print(msg, res)
        if args.gui:
            import tkinter as tk
            from tkinter import messagebox
            r = tk.Tk()
            r.withdraw()
            messagebox.showinfo("卸载完成", msg)
            r.destroy()
        return 0

    # 默认执行安装
    res = install_to_windows(in_place=args.in_place, start_now=True)
    summary = (
        f"✅ 已成功安装到 Windows！\n\n"
        f"• 安装位置：{res['install_dir']}\n"
        f"• 桌面快捷方式：{'已创建' if res['desktop_shortcut'] else '失败'}\n"
        f"• 开始菜单快捷方式：{'已创建' if res['start_menu_shortcut'] else '失败'}\n"
        f"• 开机自启：{'已启用' if res['autostart_shortcut'] else '启用失败' if res['autostart_requested'] else '已关闭'}\n"
        f"• 任务栏电量图标与桌面固定挂件：{'已启动' if res['tray_started'] else '请手动启动'}"
    )
    print(summary)
    if args.gui:
        import tkinter as tk
        from tkinter import messagebox
        r = tk.Tk()
        r.withdraw()
        messagebox.showinfo("安装成功", summary)
        r.destroy()
    return 0


if __name__ == "__main__":
    sys.exit(main())
