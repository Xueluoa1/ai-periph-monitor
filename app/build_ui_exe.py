"""Build a separate UI edition; never deploy, stop processes or alter autostart."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from app_version import VERSION


def format_resource_checklist(stage: Path) -> str:
    lines = ['[Staged resources]']
    for name in ('devices.json', 'redaction.py', 'diagnostics.py', 'device_library.py', 'update_checker.py'):
        status = 'OK' if (stage / name).is_file() else 'MISSING'
        lines.append(f'{name} {status}')
    library = stage / 'devices.json'
    if library.is_file():
        raw = library.read_bytes()
        lines.append(f'library_version: {json.loads(raw)["library_version"]}')
        lines.append(f'devices.json sha256: {hashlib.sha256(raw).hexdigest()}')
    return '\n'.join(lines)


def build(output_dir=None):
    # Fail before building if the environment cannot initialize Tcl/Tk. Otherwise
    # PyInstaller silently excludes tkinter and produces an unusable application.
    import tkinter
    probe = tkinter.Tcl()
    probe.eval('info library')
    source = Path(__file__).resolve().parent
    redaction = source.parent / 'tools' / 'peripheral_diagnostic' / 'redaction.py'
    if not redaction.is_file():
        raise FileNotFoundError(f"Missing diagnostic redaction helper: {redaction}")
    output = Path(output_dir).resolve() if output_dir else source.parent / 'release'
    output.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix='battery_ui_build_'))
    for file in source.iterdir():
        if file.suffix in ('.py', '.ico', '.png'):
            shutil.copy2(file, stage / file.name)
    shutil.copytree(source/'brand_assets', stage/'brand_assets')
    shutil.copytree(source/'fonts', stage/'fonts')
    shutil.copy2(source/'THIRD_PARTY_NOTICES.txt', stage/'THIRD_PARTY_NOTICES.txt')
    shutil.copy2(source/'devices.json', stage/'devices.json')
    shutil.copy2(redaction, stage/'redaction.py')
    command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean',
               '--onefile', '--windowed', '--name', 'DeviceBatteryViewerUI',
               '--icon', 'app_icon.ico', '--add-data', 'app_icon.ico;.',
               '--add-data', 'app_icon.png;.', '--add-data', 'brand_assets;brand_assets',
               '--add-data', 'fonts;fonts',
               '--add-data', 'devices.json;.', '--hidden-import', 'redaction',
               '--add-data', 'THIRD_PARTY_NOTICES.txt;.', '--distpath', str(stage/'dist'),
               '--workpath', str(stage/'build'), '--specpath', str(stage), 'launcher_main.py']
    log_path = output/'build.log'
    with log_path.open('w', encoding='utf8') as log:
        log.write(format_resource_checklist(stage) + '\n')
        log.flush()
        result = subprocess.run(command, cwd=stage, stdout=log, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(f'Build failed. See {log_path}')
    log_text = log_path.read_text(encoding='utf8', errors='replace')
    if 'tkinter installation is broken' in log_text or "'pyi_rth__tkinter.py'" not in log_text:
        raise RuntimeError(f'Tcl/Tk was not bundled. See {log_path}')
    target = output/f'无线外设电量监视器-v{VERSION}.exe'
    shutil.copy2(stage/'dist'/'DeviceBatteryViewerUI.exe', target)
    print(target)
    return target


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--output-dir', help='将构建写入指定目录，不覆盖正在运行的版本')
    build(parser.parse_args().output_dir)
