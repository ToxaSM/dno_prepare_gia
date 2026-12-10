"""Identify internal Windows volumes in the KDE device history."""

import json
import re
import subprocess


MICROSOFT_PARTITIONS = {
    'e3c9e316-0b5c-4db8-817d-f92df00215ae',  # Microsoft reserved
    'de94bba4-06d1-4d40-a16a-bfd50179d6ac',  # Windows recovery
    '0x27',
}


def internal_windows_volumes(devices, internal=False):
    for device in devices:
        kind = device['type']
        on_internal_disk = device.get('tran') != 'usb' if kind == 'disk' else internal
        if on_internal_disk and kind in ('disk', 'part') and (
                device.get('fstype') in ('ntfs', 'ntfs3')
                or (device.get('parttype') or '').lower() in MICROSOFT_PARTITIONS):
            name = re.sub(rb'[^a-zA-Z0-9]', lambda match: b'_%02x' % match[0][0], device['kname'].encode())
            yield '/org/freedesktop/UDisks2/block_devices/' + name.decode('ascii'), bool(device.get('mountpoint'))
        yield from internal_windows_volumes(device.get('children', []), on_internal_disk)


if __name__ == '__main__':
    data = subprocess.check_output(
        ['/usr/bin/lsblk', '--json', '--tree', '--output', 'NAME,KNAME,TRAN,TYPE,FSTYPE,PARTTYPE,MOUNTPOINT'],
        timeout=8)
    for udi, mounted in internal_windows_volumes(json.loads(data)['blockdevices']):
        print(udi, int(mounted))
