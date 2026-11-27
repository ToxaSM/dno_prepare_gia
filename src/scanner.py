"""Detect SANE devices and match the profiles written by mos-scanner-prepare."""

from pathlib import Path
import re
import shlex
import subprocess

import printers


LAUNCHER = '/usr/bin/mos-scanner-prepare'
UDEV = Path('/etc/udev/rules.d')
ALIASES = Path('/etc/sane.d/dll.aliases.d')
USB = Path('/sys/bus/usb/devices')
USB_ADDRESS = re.compile(r':libusb:(\d+):(\d+)$')
NETWORK_ADDRESS = re.compile(r'(?:^|[?&])ip=([^&\s]+)')


def profiles():
    for rule in UDEV.glob('10-msp-*.rules'):
        try:
            content = rule.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        vendor = re.search(r'ATTRS\{idVendor\}\s*==\s*"([0-9a-f]{4})"', content, re.I)
        product = re.search(r'ATTRS\{idProduct\}\s*==\s*"([0-9a-f]{4})"', content, re.I)
        if not vendor or not product or '/var/lib/mos-scanner-prepare/make-pseudonym.sh' not in content:
            continue
        alias = rule.stem[len('10-msp-'):]
        destination = ''
        try:
            for line in (ALIASES / f'{rule.stem}.alias').read_text(encoding='utf-8').splitlines():
                fields = shlex.split(line, comments=True)
                if len(fields) >= 3 and fields[:2] == ['alias', alias]:
                    destination = fields[-1]
                    break
        except (OSError, ValueError):
            pass
        yield alias, destination, (vendor[1].lower(), product[1].lower())


def usb_id(device):
    address = USB_ADDRESS.search(device)
    if not address:
        return None
    for port in USB.iterdir():
        try:
            if (int((port / 'busnum').read_text()), int((port / 'devnum').read_text())) == tuple(map(int, address.groups())):
                return (port / 'idVendor').read_text().strip().lower(), (port / 'idProduct').read_text().strip().lower()
        except (OSError, ValueError):
            continue
    return None


def status():
    try:
        result = printers.command('scanimage', '-f', '%d|%v|%m|%t%n', timeout=14)
    except FileNotFoundError:
        return None, 'Проверка недоступна: не найден scanimage.'
    except subprocess.TimeoutExpired:
        return None, 'Поиск сканеров занял слишком много времени.'
    if result.returncode:
        return None, 'Не удалось получить список сканеров через SANE.'

    saved = list(profiles())
    devices = {}
    for line in result.stdout.splitlines():
        fields = line.split('|', 3)
        if len(fields) != 4:
            continue
        device, vendor, model, kind = (item.strip() for item in fields)
        if not device:
            continue
        includes_vendor = model.casefold().startswith(vendor.casefold())
        name = model if includes_vendor or vendor.casefold() in {'escl', 'wsd'} else f'{vendor} {model}'
        name = name.strip() or device
        address = NETWORK_ADDRESS.search(kind) or NETWORK_ADDRESS.search(device)
        physical = None if address else usb_id(device)
        active = next((alias for alias, target, ids in saved if target and
                       (device == alias or (device == target and physical == ids))), '')
        config = next((alias for alias, _, ids in saved if physical == ids), '')
        if active:
            rank, description = 2, f'настроен для ГИА ({active})'
        elif config:
            rank, description = 1, f'правило ГИА сохранено ({config}), псевдоним не подтверждён'
        else:
            rank, description = 0, 'доступен через SANE, настройка ГИА не подтверждена'
        key = address[1] if address else device
        if key not in devices or devices[key][0] < rank:
            devices[key] = rank, f'{name} — {description}'
    if not devices:
        return False, 'Сканеры в SANE не обнаружены.'
    return max(rank for rank, _ in devices.values()) == 2, '\n'.join(label for _, label in devices.values())
