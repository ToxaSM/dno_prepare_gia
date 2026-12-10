"""Identify internal Windows volumes and remount known removable media."""

import configparser
import fcntl
import getpass
import json
import os
from pathlib import Path
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time


MICROSOFT_PARTITIONS = {
    'e3c9e316-0b5c-4db8-817d-f92df00215ae',  # Microsoft reserved
    'de94bba4-06d1-4d40-a16a-bfd50179d6ac',  # Windows recovery
    '0x27',
}
SYSTEM_PARTITIONS = MICROSOFT_PARTITIONS | {'c12a7328-f81f-11d2-ba4b-00a0c93ec93b', '0xef'}
FILESYSTEMS = {'exfat', 'vfat', 'ntfs', 'ntfs3', 'ext2', 'ext3', 'ext4', 'btrfs', 'xfs', 'udf', 'iso9660'}
PATH = '/usr/bin:/bin:/usr/sbin:/sbin'


def is_removable(device):
    return device.get('tran') == 'usb' or (device.get('rm') and device.get('hotplug'))


def block_devices():
    lsblk = shutil.which('lsblk', path=PATH)
    if lsblk is None:
        raise RuntimeError('не найдена команда lsblk (пакет util-linux)')
    fields = 'NAME,KNAME,PATH,TRAN,RM,HOTPLUG,TYPE,FSTYPE,PARTTYPE,UUID,MOUNTPOINT'
    data = subprocess.check_output([lsblk, '--json', '--tree', '--output', fields], timeout=8)
    return json.loads(data)['blockdevices']


def internal_windows_volumes(devices, internal=False):
    for device in devices:
        kind = device['type']
        on_internal_disk = not is_removable(device) if kind == 'disk' else internal
        if on_internal_disk and kind in ('disk', 'part') and (
                device.get('fstype') in ('ntfs', 'ntfs3')
                or (device.get('parttype') or '').lower() in MICROSOFT_PARTITIONS):
            name = re.sub(rb'[^a-zA-Z0-9]', lambda match: b'_%02x' % match[0][0], device['kname'].encode())
            yield '/org/freedesktop/UDisks2/block_devices/' + name.decode('ascii'), bool(device.get('mountpoint'))
        yield from internal_windows_volumes(device.get('children', []), on_internal_disk)


def disk_generation(device):
    # A device name can be reused between consecutive scans after a quick reconnect.
    try:
        return (Path('/sys/class/block') / device['kname'] / 'diskseq').read_text(encoding='ascii').strip()
    except OSError:
        return ''


def removable_volumes(devices, removable=False, generation=''):
    for device in devices:
        kind = device['type']
        if kind == 'disk':
            attached = is_removable(device)
            device_generation = disk_generation(device) if attached else ''
        else:
            attached = removable
            device_generation = generation
        if (attached and kind in ('disk', 'part') and device.get('fstype') in FILESYSTEMS and device.get('uuid')
                and (device.get('parttype') or '').lower() not in SYSTEM_PARTITIONS):
            yield (device['path'], device['uuid'], device_generation), device.get('mountpoint')
        yield from removable_volumes(device.get('children', []), attached, device_generation)


def plasma_settings(config):
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.read(config / 'kded_device_automounterrc', encoding='utf-8')
    return tuple(parser.getboolean('General', option, fallback=False)
                 for option in ('AutomountEnabled', 'AutomountOnLogin', 'AutomountOnPlugin'))


def save_known(path, known):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False, encoding='utf-8') as stream:
        temporary = Path(stream.name)
        try:
            json.dump(sorted(known), stream)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def watch(config, known_path, mount_events):
    udisksctl = shutil.which('udisksctl', path=PATH)
    if udisksctl is None:
        raise RuntimeError('не найдена команда udisksctl')
    try:
        known = set(json.loads(known_path.read_text(encoding='utf-8')))
    except (OSError, ValueError, TypeError):
        known = set()
    media_paths = {Path('/run/media') / getpass.getuser(), Path('/media') / getpass.getuser()}
    seen = None
    pending = {}
    while True:
        try:
            enabled, on_login, on_attach = plasma_settings(config)
            volumes = dict(removable_volumes(block_devices()))
            for device in tuple(pending):
                if not enabled or device not in volumes or volumes[device]:
                    pending.pop(device)
            if enabled:
                # Only learn media mounted by the current desktop user.
                mounted_here = {uuid for (_, uuid, _), point in volumes.items()
                                if point and Path(point).parent in media_paths}
                if mounted_here - known:
                    known.update(mounted_here)
                    save_known(known_path, known)
                previous = seen or set()
                should_mount = on_login if seen is None else on_attach
                if should_mount:
                    for device in volumes.keys() - previous:
                        if device[1] in known and not volumes[device]:
                            # Give KDE time to mount first. A mount event cancels the fallback.
                            pending[device] = time.monotonic() + 1.5
            # Do not remount a volume simply because the user unmounted it.
            seen = set(volumes)
            for device, deadline in tuple(pending.items()):
                if time.monotonic() >= deadline:
                    pending.pop(device)
                    result = subprocess.run([udisksctl, 'mount', '--no-user-interaction', '--block-device', device[0]],
                                            capture_output=True, text=True, timeout=15)
                    if result.returncode:
                        print(result.stderr.strip(), file=sys.stderr, flush=True)
        except (OSError, ValueError, KeyError, configparser.Error, subprocess.SubprocessError) as error:
            print(f'Автомонтирование USB: {error}', file=sys.stderr, flush=True)
        mount_events.poll(1000 if pending else 2000)


def run_watch():
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    if not runtime or os.geteuid() == 0:
        raise RuntimeError('запустите помощник из пользовательского сеанса KDE')
    config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'dno-gia'
    state.mkdir(parents=True, exist_ok=True)
    with (Path(runtime) / 'dno-gia-usb.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with Path('/proc/self/mountinfo').open(encoding='utf-8') as mount_table:
            mount_events = select.poll()
            mount_events.register(mount_table, select.POLLPRI)
            watch(config, state / 'known-usb.json', mount_events)


if __name__ == '__main__':
    try:
        if sys.argv[1:] == ['--watch']:
            run_watch()
        else:
            for udi, mounted in internal_windows_volumes(block_devices()):
                print(udi, int(mounted))
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
        raise SystemExit(f'Автомонтирование KDE: {error}') from None
