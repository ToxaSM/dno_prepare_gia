"""Build the flat compatibility ZIP and stage files for rpmbuild."""

import argparse
import ast
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
WHEEL = ('https://files.pythonhosted.org/packages/08/c3/'
         'e04f004a53c00dc01126b6f998264cef672c6883c36aa4bd65845a8eb4c0/'
         'tkinterdnd2-0.4.3-py3-none-any.whl')
WHEEL_SHA256 = '8804f5d2e2a99713ec93e85384397fec6bf66fdf2065e3750938d55018971c4a'
SOURCE = ('backup_inventory.py', 'btrfs_backups.py', 'bug_report.py', 'console.py', 'cryptopro_license.py', 'dno-gia', 'DNO_Prepare_GIA_2026_9.sh', 'exam_software.py',
          'ext4_backups.py', 'gia-admin', 'gia_askpass.sh', 'gia_gui.py', 'ide_checks.py', 'install_bundle.py', 'license_dialog.py', 'printers.py',
          'participants.py', 'preparation_profile.py', 'recovery.py', 'release_updates.py', 'scanner.py', 'setup_actions.py', 'startup_diagnostics.py',
          'station_versions.py', 'usb_automount.py', 'user_backups.py')
TKDND = ('libtkdnd2.9.4.so', 'pkgIndex.tcl', 'tkdnd.tcl', 'tkdnd_compat.tcl', 'tkdnd_generic.tcl',
         'tkdnd_macosx.tcl', 'tkdnd_unix.tcl', 'tkdnd_utils.tcl', 'tkdnd_windows.tcl')
SECRET = re.compile(rb'\b[A-Z0-9]{5}(?:-[A-Z0-9]{5}){4}\b|KPLIC=|BEGIN [A-Z ]*PRIVATE KEY'
                    rb'|\$6\$[./0-9A-Za-z]{1,16}\$[./0-9A-Za-z]{86}')


def content(wheel):
    resources = [*(ROOT / 'src' / name for name in SOURCE), ROOT / 'README.md', ROOT / 'data/station-versions.json',
                 *(ROOT / 'assets' / name for name in ('dno-gia.png', 'dno-gia-header.png')),
                 *(ROOT / 'packaging' / name for name in ('install_mos12.sh', 'dno-gia.desktop', 'ru.dno.gia.policy'))]
    result = {}
    for path in resources:
        data = path.read_bytes().replace(b'\r\n', b'\n') if path.suffix != '.png' else path.read_bytes()
        if path.suffix != '.png' and SECRET.search(data):
            raise ValueError(f'В {path.name} обнаружен лицензионный номер или закрытый ключ.')
        if path.suffix == '.py':
            ast.parse(data, filename=str(path))
        result[path.name] = data
    if wheel:
        payload = wheel.read_bytes()
    else:
        with urlopen(WHEEL, timeout=20) as response:
            payload = response.read(1024 * 1024)
    if sha256(payload).hexdigest() != WHEEL_SHA256:
        raise ValueError('Контрольная сумма сборки TkDND не совпадает.')
    with ZipFile(BytesIO(payload)) as bundle:
        for name in TKDND:
            result[name] = bundle.read(f'tkinterdnd2/tkdnd/linux-x64/{name}')
        result['TKDND-LICENSE'] = bundle.read('tkinterdnd2-0.4.3.dist-info/LICENSE')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--wheel', type=Path, help='проверяемый локальный wheel TkinterDnD2')
    parser.add_argument('--output', type=Path, default=ROOT / 'dist')
    parser.add_argument('--rpm-only', action='store_true', help='подготовить только файлы для сборки RPM')
    args = parser.parse_args()
    files = content(args.wheel)
    runtime = args.output / 'runtime'
    runtime.mkdir(parents=True, exist_ok=True)
    modes = {name: 0o755 if name.endswith('.sh') or name in ('gia-admin', 'dno-gia') else 0o644 for name in files}
    for name, data in files.items():
        target = runtime / name
        target.write_bytes(data)
        target.chmod(modes[name])
    if args.rpm_only:
        print(runtime)
        return
    archive = args.output / 'GIA-MOS12-GUI.zip'
    with ZipFile(archive, 'w') as bundle:
        for name, data in sorted(files.items()):
            entry = ZipInfo(f'GIA-MOS12-GUI/{name}')
            entry.create_system = 3
            entry.external_attr = (0o100000 | modes[name]) << 16
            bundle.writestr(entry, data, ZIP_DEFLATED, compresslevel=9)
    with ZipFile(archive) as bundle:
        if bundle.testzip() is not None or any(
                bundle.read(f'GIA-MOS12-GUI/{name}') != data for name, data in files.items()):
            raise ValueError('Не удалось подтвердить целостность установочного ZIP.')
    print(f'{archive} ({archive.stat().st_size} bytes)')


if __name__ == '__main__':
    main()
