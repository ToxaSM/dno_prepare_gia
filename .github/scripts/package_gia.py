from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
import argparse
import ast
import re
import sys
from types import ModuleType

arguments = argparse.ArgumentParser(description='Build the MOS12 installation archive.')
arguments.add_argument('--source', type=Path, default=Path('outputs'))
arguments.add_argument('--output', type=Path, default=Path('outputs/GIA-MOS12-GUI.zip'))
options = arguments.parse_args()
out = options.source
sys.dont_write_bytecode = True
sys.path.insert(0, str(out.resolve()))
if sys.platform == 'win32':
    sys.modules['fcntl'] = ModuleType('fcntl')
import printers

brother = printers.Device('Brother HL-5240', 'Brother HL-5240', 'usb://Brother/HL-5240?serial=AB', usb=True)
assert printers.recipe(brother).packages == ('printer-driver-brlaser', 'mupdf')
assert printers.choose_driver(brother, [('hl5240', 'Brother HL-5240, using brlaser'), ('hl5240a', 'Brother HL-5240A')]) == 'hl5240'
xerox = printers.Device('Xerox WorkCentre 3335', 'Xerox WorkCentre 3335', usb=True)
assert printers.choose_driver(xerox, [('pcl', 'Generic PCL Laser Printer')]) == 'pcl'
hp_usb = printers.Device('HP', 'HP', 'usb://HP/LaserJet?serial=AB', usb=True)
hp_backend = printers.Device('HP', 'HP', 'hp:/usb/LaserJet?serial=AB', usb=True)
hp_other = printers.Device('HP', 'HP', 'usb://HP/LaserJet?serial=CD', usb=True)
assert len(printers.merge_devices([hp_usb, hp_backend, hp_other])) == 2
assert printers.choose_driver(hp_usb, []) == ''

names = ('DNO_Prepare_GIA_2026_9.sh', 'gia_gui.py', 'gia_askpass.sh', 'printers.py', 'exam_software.py', 'btrfs_backups.py',
         'startup_diagnostics.py', 'ide_checks.py', 'setup_actions.py', 'user_backups.py', 'scanner.py', 'release_updates.py',
         'install_mos12.sh', 'gia-admin', 'dno-gia.desktop', 'dno-gia.png', 'dno-gia-header.png',
         'ru.dno.gia.policy', 'README.md')
archive = options.output
with ZipFile(archive, 'w', ZIP_DEFLATED, compresslevel=9) as bundle:
    for name in names:
        content = (out / name).read_bytes()
        if name.endswith('.png'):
            assert content.startswith(b'\x89PNG\r\n\x1a\n'), name
        else:
            assert not re.search(rb'\b[A-Z0-9]{5}(?:-[A-Z0-9]{5}){4}\b|KPLIC=|BEGIN [A-Z ]*PRIVATE KEY', content), name
            assert b'\r\n' not in content, name
        if name.endswith('.py'):
            ast.parse(content)
        entry = ZipInfo(f'GIA-MOS12-GUI/{name}')
        entry.create_system = 3
        entry.external_attr = (0o100755 if name.endswith('.sh') or name == 'gia-admin' else 0o100644) << 16
        bundle.writestr(entry, content, ZIP_DEFLATED, compresslevel=9)
with ZipFile(archive) as bundle:
    assert bundle.testzip() is None
    for name in names:
        assert bundle.read(f'GIA-MOS12-GUI/{name}') == (out / name).read_bytes()
print(f'PASS: fixture driver selection, USB identity and ZIP integrity ({archive.stat().st_size} bytes)')
