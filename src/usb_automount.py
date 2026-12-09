"""Mount newly attached USB filesystems in the user's KDE session."""

import fcntl
import json
import os
from pathlib import Path
import subprocess
import time


FILESYSTEMS = {'exfat', 'vfat', 'ntfs', 'ntfs3', 'ext2', 'ext3', 'ext4', 'btrfs', 'xfs', 'udf', 'iso9660'}
SYSTEM_PARTITIONS = {
    'c12a7328-f81f-11d2-ba4b-00a0c93ec93b',  # EFI
    'e3c9e316-0b5c-4db8-817d-f92df00215ae',  # Microsoft reserved
    'de94bba4-06d1-4d40-a16a-bfd50179d6ac',  # Windows recovery
    '0xef', '0x27',
}


def usb_volumes(devices, usb=False):
    for disk in devices:
        attached = disk.get('tran') == 'usb' if disk['type'] == 'disk' else usb
        if (attached and disk['type'] in ('disk', 'part') and disk.get('fstype') in FILESYSTEMS
                and (disk.get('parttype') or '').lower() not in SYSTEM_PARTITIONS):
            yield (disk['path'], disk.get('uuid')), bool(disk.get('mountpoint'))
        yield from usb_volumes(disk.get('children', []), attached)


def monitor():
    seen = set()
    while True:
        try:
            data = subprocess.check_output(
                ['/usr/bin/lsblk', '--json', '--tree', '--output', 'NAME,PATH,TRAN,TYPE,FSTYPE,PARTTYPE,UUID,MOUNTPOINT'],
                timeout=8)
            volumes = dict(usb_volumes(json.loads(data)['blockdevices']))
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            print(f'Автомонтирование USB: {error}', flush=True)
        else:
            for path, uuid in volumes.keys() - seen:
                if volumes[path, uuid]:
                    continue
                try:
                    subprocess.run(['/usr/bin/udisksctl', 'mount', '--no-user-interaction', '--block-device', path],
                                   stdin=subprocess.DEVNULL, check=True, timeout=20)
                except (OSError, subprocess.SubprocessError) as error:
                    print(f'Автомонтирование USB: {path}: {error}', flush=True)
            # A manual unmount doesn't remount a device until the next attachment.
            seen = set(volumes)
        time.sleep(2)


if __name__ == '__main__' and os.geteuid() != 0 and os.environ.get('XDG_RUNTIME_DIR'):
    with (Path(os.environ['XDG_RUNTIME_DIR']) / 'dno-gia-usb.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            monitor()
