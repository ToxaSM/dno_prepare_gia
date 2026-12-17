"""Paired Btrfs snapshots for the MOS12 root and home subvolumes."""

from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
from uuid import uuid4

import backup_inventory
import printers


STORE_NAME = '.dno-gia-backups'
NAME = re.compile(r'[@A-Za-z0-9_-]+\Z')
COPY_ID = re.compile(r'\d{8}T\d{12}Z-[0-9a-f]{8}\Z')
TX_ID = re.compile(r'[0-9a-f]{32}\Z')
FS_UUID = re.compile(r'[a-f0-9-]{36}\Z')
PARTS = ('root', 'home')


@dataclass(frozen=True)
class Layout:
    uuid: str
    names: tuple
    mounted: tuple
    boot_kernel: str = ''
    restore_problem: str = ''
    boot_initrd: str = ''
    separate_boot_uuid: str = ''


def mount_row(target):
    response = printers.checked('findmnt', '--json', '--target', target,
                                '--output', 'TARGET,FSTYPE,FSROOT,UUID,OPTIONS')
    return json.loads(response)['filesystems'][0]


def mount_options(value):
    return dict(item.split('=', 1) for item in value.split(',') if '=' in item)


def boot_layout(fstab, filesystem):
    rows = [line.split() for line in fstab.splitlines() if line.strip() and not line.lstrip().startswith('#')]
    names = []
    for target in ('/', '/home'):
        entries = [fields for fields in rows if len(fields) >= 4 and fields[1] == target]
        if len(entries) != 1:
            raise RuntimeError(f'В fstab не найдено однозначное монтирование {target}.')
        source, _, kind, options, *_ = entries[0]
        settings = mount_options(options)
        subvol = settings.get('subvol', '').lstrip('/')
        if source.lower() != ('UUID=' + filesystem).lower() or kind != 'btrfs' or 'subvolid' in settings or not NAME.fullmatch(subvol):
            raise RuntimeError(f'В fstab для {target} ожидается именованный подтом общей Btrfs.')
        names.append(subvol)
    if names[0] == names[1]:
        raise RuntimeError('Для резервирования нужны отдельные подтома / и /home.')
    return tuple(names)


def separate_boot_files(boot, boot_uuid, filesystem, subvolume, kernel, initrd):
    if not kernel or not initrd:
        raise RuntimeError('На /boot не найдены образ текущего ядра и соответствующий initramfs.')
    grub = boot / 'grub2'
    config = (grub / 'grub.cfg').read_text(encoding='utf-8')
    defaults = re.findall(r'^\s*set\s+default=([^\n]+)$', config, re.M)
    defaults = [value.strip().strip('"\'') for value in defaults]
    if '${next_entry}' in defaults or '${saved_entry}' in defaults:
        env = printers.checked('grub2-editenv', str(grub / 'grubenv'), 'list')
        variables = dict(row.split('=', 1) for row in env.splitlines() if '=' in row)
        if variables.get('next_entry') or variables.get('prev_saved_entry'):
            raise RuntimeError('В GRUB задана разовая загрузка. Проверку можно повторить после обычной загрузки.')
        defaults = [variables.get('saved_entry', '') if value == '${saved_entry}' else value
                    for value in defaults if value != '${next_entry}']
    if len(set(defaults)) != 1 or not defaults[0]:
        raise RuntimeError('Не удалось однозначно определить пункт GRUB по умолчанию.')
    default = defaults[0]
    entries = list(re.finditer(r'^(menuentry|submenu)\s+([^\n]+)\{\s*\n', config, re.M))
    if default.isdecimal():
        index = int(default)
        selected = entries[index:index + 1]
    else:
        selected = []
        for entry in entries:
            fields = shlex.split(entry[2])
            identifiers = (fields[index + 1] for index, field in enumerate(fields[:-1])
                           if field in ('--id', '$menuentry_id_option', '${menuentry_id_option}'))
            if fields and (default == fields[0] or default in identifiers):
                selected.append(entry)
    if len(selected) != 1 or selected[0][1] != 'menuentry':
        raise RuntimeError('Пункт GRUB по умолчанию не удалось проверить.')
    body, end, _ = config[selected[0].end():].partition('\n}\n')
    linux = re.findall(r'^\s*linux(?:efi|16)?\s+([^\n]+)', body, re.M)
    ramdisk = re.findall(r'^\s*initrd(?:efi|16)?\s+([^\n]+)', body, re.M)
    if not end or len(linux) != 1 or len(ramdisk) != 1:
        raise RuntimeError('В пункте GRUB по умолчанию не определены ядро и initramfs.')
    image, *arguments = shlex.split(linux[0])
    flags = [value for value in arguments if value.startswith('rootflags=')]
    roots = [value.lower() for value in arguments if value.startswith('root=')]
    settings = mount_options(flags[0].split('=', 1)[1]) if len(flags) == 1 else {}
    search = re.findall(r'^\s*search\s+([^\n]+)', body, re.M)
    if (image != '/' + kernel or shlex.split(ramdisk[0]) != ['/' + initrd]
            or roots != ['root=uuid=' + filesystem] or settings.get('subvol', '').lstrip('/') != subvolume
            or 'subvolid' in settings or not search
            or any(not {'--fs-uuid', '--set=root', boot_uuid}.issubset(shlex.split(row)) for row in search)):
        raise RuntimeError('Пункт GRUB по умолчанию должен загружать текущее ядро с /boot и выбирать правильный подтом Btrfs.')
    for name in (kernel, initrd):
        if not safe_file(boot, name, location='на разделе /boot').stat().st_size:
            raise RuntimeError(f'На разделе /boot файл {name} пуст.')


def system_layout():
    roots = [mount_row(path) for path in ('/', '/home')]
    filesystem = roots[0].get('uuid') or ''
    if not FS_UUID.fullmatch(filesystem) or any(row['fstype'] != 'btrfs' or row['uuid'] != filesystem or row['target'] != target
                                               for row, target in zip(roots, ('/', '/home'))):
        raise RuntimeError('Нужны отдельные подтома / и /home на одной Btrfs.')
    names = tuple((row.get('fsroot') or '').lstrip('/') for row in roots)
    if len(set(names)) != 2 or not all(NAME.fullmatch(name) for name in names):
        raise RuntimeError('Для снимков нужны отдельные подтома / и /home верхнего уровня Btrfs.')
    mounted = tuple(int(mount_options(row['options']).get('subvolid', '0')) for row in roots)
    if any(volume <= 5 for volume in mounted) or mounted[0] == mounted[1]:
        raise RuntimeError('Не удалось определить отдельные смонтированные подтома / и /home.')
    try:
        if boot_layout(Path('/etc/fstab').read_text(encoding='utf-8'), filesystem) != names:
            raise RuntimeError('Подтома в fstab не совпадают со смонтированными.')
    except (OSError, ValueError, RuntimeError) as error:
        return Layout(filesystem, names, mounted, restore_problem=f'Восстановление отключено. {error}')
    args = dict(item.split('=', 1) for item in Path('/proc/cmdline').read_text(encoding='utf-8').split() if '=' in item)
    flags = mount_options(args.get('rootflags', ''))
    kernel = Path(args.get('BOOT_IMAGE', '')).name
    release = kernel.partition('vmlinuz-')[2] if kernel.startswith('vmlinuz-') else ''
    initrd = next((name for name in (f'initrd-{release}.img', f'initramfs-{release}.img')
                   if release and Path('/boot', name).is_file()), '')
    problem = ''
    boot_uuid = ''
    if flags.get('subvol', '').lstrip('/') != names[0] or 'subvolid' in flags or args.get('root', '').lower() != ('UUID=' + filesystem).lower():
        problem = 'Загрузчик должен выбирать корневой подтом по имени и UUID файловой системы.'
    else:
        boot = mount_row('/boot')
        if boot['target'] == '/' and (not release or not initrd):
            problem = 'Для проверки загрузки нужны образ ядра и соответствующий initramfs.'
        elif boot['target'] != '/':
            boot_uuid = boot.get('uuid') or ''
            if boot['target'] != '/boot' or boot['fstype'] != 'ext4' or not FS_UUID.fullmatch(boot_uuid):
                problem = 'Не удалось проверить отдельный раздел /boot. Поддерживается /boot на ext4 с UUID.'
            elif release != os.uname().release:
                problem = 'Образ ядра в параметрах загрузки не соответствует запущенному ядру.'
            else:
                try:
                    separate_boot_files(Path('/boot'), boot_uuid, filesystem, names[0], kernel, initrd)
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                    problem = f'Проверка отдельного /boot: {error}'
    return Layout(filesystem, names, mounted, kernel, problem, initrd, boot_uuid)


@contextmanager
def mounted_top(layout, writable):
    directory = Path(tempfile.mkdtemp(prefix='dno-gia-btrfs-', dir='/run'))
    mounted = False
    try:
        flags = 'subvolid=5,' + ('rw' if writable else 'ro')
        printers.checked('mount', '-t', 'btrfs', '-o', flags, 'UUID=' + layout.uuid, str(directory), timeout=30)
        mounted = True
        yield directory
    finally:
        if mounted:
            printers.checked('umount', str(directory), timeout=25)
        directory.rmdir()


def btrfs(*args):
    return printers.checked('btrfs', *map(str, args), timeout=180)


def subvol_id(path):
    output = btrfs('subvolume', 'show', path)
    match = re.search(r'^\s*Subvolume ID:\s*(\d+)', output, re.M)
    if not match:
        raise RuntimeError(f'Btrfs не вернула идентификатор подтома {path.name}.')
    return int(match[1])


def read_only(path):
    return btrfs('property', 'get', '-ts', path, 'ro').strip() == 'ro=true'


def exchange(left, right):
    # RENAME_EXCHANGE preserves both subvolume names even if one swap fails.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(left), -100, os.fsencode(right), 2):
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno), str(left))


def write_json(path, value):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        json.dump(value, file, ensure_ascii=False)
        file.write('\n')
        file.flush()
        os.fsync(file.fileno())
    try:
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


@dataclass(frozen=True)
class Copy:
    key: str
    date: str
    reason: str
    paths: tuple

    def row(self):
        return {'id': self.key, 'date': self.date, 'reason': self.reason}


class Store:
    def __init__(self, top, layout):
        self.top = top
        self.layout = layout
        self.active = tuple(top / name for name in layout.names)
        self.base = top / STORE_NAME
        self.copies = self.base / 'copies'
        self.transactions = self.base / 'transactions'
        self.pending = self.base / 'restore.json'
        self.audit_log = self.base / 'backups.log'
        if os.path.lexists(self.base) and (self.base.is_symlink() or not self.base.is_dir() or self.base.stat().st_uid != 0
                                             or self.base.stat().st_mode & 0o022):
            raise RuntimeError('Каталог резервных копий должен принадлежать root и быть защищён от записи другими пользователями.')

    def initialize(self):
        for path in (self.base, self.copies, self.transactions):
            path.mkdir(mode=0o700, exist_ok=True)

    def audit(self, event):
        line = f'{timestamp()}  {event}\n'
        with self.audit_log.open('a', encoding='utf-8') as log:
            log.write(line)
            log.flush()
            os.fsync(log.fileno())

    def history(self):
        result = []
        if self.copies.exists():
            for folder in self.copies.iterdir():
                if not COPY_ID.fullmatch(folder.name) or not folder.is_dir() or folder.is_symlink():
                    continue
                metadata = folder / 'copy.json'
                paths = tuple(folder / part for part in PARTS)
                if metadata.is_file() and all(path.is_dir() and not path.is_symlink() for path in paths):
                    info = json.loads(metadata.read_text(encoding='utf-8'))
                    result.append(Copy(folder.name, info['date'], info['reason'], paths))
        # Package btrfs-snapshot-gui 2.6 creates [prefix-]root/home-YYYY-MM-DD-HH-MM at level 5.
        pattern = re.compile(r'(?:(?P<prefix>[A-Za-z0-9]+)-)?(?P<name>' + '|'.join(map(re.escape, self.layout.names))
                             + r')-(?P<date>\d{4}-\d\d-\d\d-\d\d-\d\d)\Z')
        groups = {}
        for folder in self.top.iterdir():
            found = pattern.fullmatch(folder.name)
            if found and folder.is_dir() and not folder.is_symlink():
                key = found['prefix'] or '', found['date']
                groups.setdefault(key, {})[found['name']] = folder
        for (prefix, stamp), grouped in groups.items():
            if all(name in grouped for name in self.layout.names):
                paths = tuple(grouped[name] for name in self.layout.names)
                if all(path.stat().st_ino == 256 and read_only(path) for path in paths):
                    try:
                        date = datetime.strptime(stamp, '%Y-%m-%d-%H-%M').astimezone(timezone.utc).isoformat(timespec='seconds')
                    except ValueError:
                        continue
                    result.append(Copy(f'legacy-{prefix}-{stamp}', date, 'Штатная утилита Btrfs', paths))
        return sorted(result, key=lambda copy: copy.date, reverse=True)

    def get_copy(self, key):
        for copy in self.history():
            if copy.key == key:
                if not all(read_only(path) for path in copy.paths):
                    break
                return copy
        raise RuntimeError('Полная резервная копия не найдена. Обновите список.')

    def visible_ids(self):
        return tuple(subvol_id(path) for path in self.active)

    def restore_state(self):
        if not self.pending.is_file():
            return '', None
        state = json.loads(self.pending.read_text(encoding='utf-8'))
        if not TX_ID.fullmatch(state.get('transaction', '')):
            raise RuntimeError('Журнал восстановления повреждён.')
        current = self.visible_ids()
        stage_ids = tuple(state['new'])
        old_ids = tuple(state['old'])
        if current == stage_ids and self.layout.mounted in {stage_ids, old_ids}:
            return ('booted' if self.layout.mounted == stage_ids else 'restart'), state
        if current == old_ids and self.layout.mounted == old_ids:
            return 'aborted', state
        return 'interrupted', state

    def state(self):
        stage, _ = self.restore_state()
        audit = ''
        if self.audit_log.is_file():
            with self.audit_log.open('rb') as file:
                file.seek(max(0, self.audit_log.stat().st_size - 120000))
                audit = file.read().decode('utf-8', errors='replace')
        rows = []
        copies = self.history()
        sizes = backup_inventory.sizes((path for copy in copies for path in copy.paths), apparent=True)
        for copy in copies:
            row = copy.row()
            row['bytes'] = backup_inventory.total(sizes.get(path) for path in copy.paths)
            if not self.layout.restore_problem:
                try:
                    row['restore_kernel'] = self.check_restore_copy(copy)
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                    row['restore_problem'] = str(error)
            rows.append(row)
        return {'copies': rows, 'status': stage,
                'problem': self.layout.restore_problem, 'audit': audit}

    def check_active(self):
        state, record = self.restore_state()
        if state == 'restart':
            raise RuntimeError('Восстановление подготовлено. Для следующей операции сначала перезагрузите компьютер.')
        if state == 'interrupted':
            raise RuntimeError(f'Восстановление прервано. Сохранены подтома и журнал в {STORE_NAME}/transactions/{record["transaction"]}.')
        if self.visible_ids() != self.layout.mounted:
            raise RuntimeError('Смонтированные подтома изменились. Обновите список резервных копий.')
        return state, record

    def validate_active(self):
        state, record = self.check_active()
        if state in {'booted', 'aborted'}:
            retired = self.transactions / record['transaction']
            retained = tuple(record['old'] if state == 'booted' else record['new'])
            for part, expected in zip(PARTS, retained):
                path = retired / part
                if path.exists() and subvol_id(path) != expected:
                    raise RuntimeError(f'Проверьте незавершённую операцию в {STORE_NAME}/transactions/{record["transaction"]}.')
            self.remove_staged(retired)
            self.audit('Восстановление подтверждено после загрузки.' if state == 'booted' else 'Незавершённая подготовка очищена.')
            self.pending.unlink()
            btrfs('filesystem', 'sync', self.top)

    def check_nested(self):
        listing = btrfs('subvolume', 'list', self.top)
        for path in re.findall(r' path (.*)$', listing, re.M):
            if any(path.startswith(name + '/') for name in self.layout.names):
                raise RuntimeError(f'Обнаружен вложенный подтом {path}. Для него нужна отдельная копия.')

    def remove_staged(self, directory):
        if not directory.exists():
            return
        for part in PARTS:
            path = directory / part
            if path.exists():
                btrfs('subvolume', 'delete', path)
        metadata = directory / 'copy.json'
        if metadata.is_file():
            metadata.unlink()
        directory.rmdir()

    def create(self, reason='Вручную'):
        self.initialize()
        self.validate_active()
        self.check_nested()
        key = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ-') + uuid4().hex[:8]
        stage = self.copies / ('.creating-' + key)
        stage.mkdir(mode=0o700)
        try:
            btrfs('filesystem', 'sync', self.top)
            for source, part in zip(self.active, PARTS):
                btrfs('subvolume', 'snapshot', '-r', source, stage / part)
            write_json(stage / 'copy.json', {'date': timestamp(), 'reason': reason})
            stage.rename(self.copies / key)
        except Exception:
            self.remove_staged(stage)
            raise
        self.audit(f'Создана резервная копия {key} ({reason}).')
        btrfs('filesystem', 'sync', self.top)
        return key

    def delete(self, key):
        self.initialize()
        self.validate_active()
        self.delete_copy(self.get_copy(key))

    def delete_all(self, expected):
        self.initialize()
        self.validate_active()
        copies = {copy.key: copy for copy in self.history()}
        if any(not read_only(path) for copy in copies.values() for path in copy.paths):
            raise RuntimeError('Одна из системных копий больше не является снимком только для чтения.')
        return backup_inventory.delete_confirmed(copies, expected, self.delete_copy)

    def delete_copy(self, copy):
        key = copy.key
        stage = self.copies / ('.deleting-' + uuid4().hex)
        if COPY_ID.fullmatch(key):
            copy.paths[0].parent.rename(stage)
        else:
            stage.mkdir(mode=0o700)
            moved = []
            try:
                for source, part in zip(copy.paths, PARTS):
                    source.rename(stage / part)
                    moved.append((source, stage / part))
            except Exception:
                for source, temporary in reversed(moved):
                    temporary.rename(source)
                stage.rmdir()
                raise
        self.audit(f'Подтома копии {key} перемещены для удаления.')
        self.remove_staged(stage)
        self.audit(f'Удалена резервная копия {key}.')
        btrfs('filesystem', 'sync', self.top)

    def check_restore_copy(self, copy):
        if self.layout.restore_problem:
            raise RuntimeError(self.layout.restore_problem)
        if not all(read_only(path) for path in copy.paths):
            raise RuntimeError('Для восстановления нужна полная копия из двух снимков только для чтения.')
        root = copy.paths[0]
        fstab = safe_file(root, 'etc/fstab').read_text(encoding='utf-8')
        if boot_layout(fstab, self.layout.uuid) != self.layout.names:
            raise RuntimeError('В снимке корня задана другая схема подтомов в fstab.')
        release = self.layout.boot_kernel.partition('vmlinuz-')[2]
        if self.layout.separate_boot_uuid:
            boot_rows = [line.split() for line in fstab.splitlines() if not line.lstrip().startswith('#')]
            boot_rows = [row for row in boot_rows if len(row) >= 4 and row[1] == '/boot']
            expected = ('uuid=' + self.layout.separate_boot_uuid, '/boot', 'ext4')
            if len(boot_rows) != 1 or tuple(part.lower() for part in boot_rows[0][:3]) != expected:
                raise RuntimeError('В fstab снимка указан другой раздел /boot.')
            for prefix in ('lib/modules', 'usr/lib/modules'):
                modules = (root / prefix / release).resolve()
                if (root.resolve() in modules.parents and (modules / 'kernel').is_dir()
                        and (modules / 'modules.dep').is_file() and (modules / 'modules.dep').stat().st_size):
                    return release
            raise RuntimeError(f'В снимке отсутствуют модули для ядра {release}, выбранного в GRUB по умолчанию.')
        for name in (self.layout.boot_kernel, self.layout.boot_initrd):
            if name:
                safe_file(root, 'boot/' + name)
        return release

    def restore(self, key, preserve, expected_kernel=None):
        copy = self.get_copy(key)
        release = self.check_restore_copy(copy)
        if expected_kernel is not None and release != expected_kernel:
            raise RuntimeError('Параметры загрузки изменились. Обновите список копий и повторите проверку.')
        self.initialize()
        self.validate_active()
        self.check_nested()
        if preserve:
            self.create('Перед восстановлением')

        transaction = uuid4().hex
        stage = self.transactions / transaction
        stage.mkdir(mode=0o700)
        replacements = tuple(stage / part for part in PARTS)
        try:
            for source, dest in zip(copy.paths, replacements):
                btrfs('subvolume', 'snapshot', source, dest)
            record = {'transaction': transaction, 'old': self.visible_ids(), 'new': tuple(map(subvol_id, replacements))}
            write_json(self.pending, record)
            btrfs('filesystem', 'sync', self.top)
        except Exception:
            if not self.pending.exists():
                self.remove_staged(stage)
            raise

        swapped = []
        try:
            for dest, replacement in zip(self.active, replacements):
                exchange(dest, replacement)
                swapped.append((dest, replacement))
        except OSError as error:
            try:
                for dest, replacement in reversed(swapped):
                    exchange(dest, replacement)
                btrfs('filesystem', 'sync', self.top)
            except (OSError, RuntimeError) as rollback_error:
                raise RuntimeError(f'Проверьте состояние подтомов вручную. Журнал операции {transaction}: {rollback_error}') from error
            self.audit(f'Переключение подтомов отменено: {error}.')
            raise
        self.audit(f'Подготовлено восстановление {key} ({transaction}). Для применения нужна перезагрузка.')
        btrfs('filesystem', 'sync', self.top)


def safe_file(root, name, location='в снимке корня'):
    path = (root / name).resolve()
    if root.resolve() not in path.parents or not path.is_file():
        raise RuntimeError(f'Файл {name}, нужный для загрузки, отсутствует {location}.')
    return path


def execute(request):
    action = request['action']
    if action not in {'list', 'create', 'delete', 'delete-all', 'restore', 'restore-result'}:
        raise ValueError('Неизвестное действие с резервными копиями.')
    with printers.locked():
        layout = system_layout()
        with mounted_top(layout, writable=action not in {'list', 'restore-result'}) as top:
            store = Store(top, layout)
            if action == 'restore-result':
                status, record = store.restore_state()
                return {'status': status, 'id': record['transaction']} if record else None
            try:
                if action == 'create':
                    store.create()
                elif action == 'delete':
                    store.delete(request['id'])
                elif action == 'delete-all':
                    removed = store.delete_all(request['ids'])
                    return {**store.state(), 'deleted': removed}
                elif action == 'restore':
                    store.restore(request['id'], request.get('preserve') is True, request.get('expected_kernel'))
                return store.state()
            except (OSError, RuntimeError, ValueError) as error:
                if action != 'list' and store.base.is_dir():
                    try:
                        store.audit(f'Ошибка операции {action}: {error}')
                    except OSError:
                        pass
                raise


def create_before_preparation():
    with printers.locked():
        layout = system_layout()
        with mounted_top(layout, writable=True) as top:
            return Store(top, layout).create('Перед подготовкой к ГИА')


def check_backup_plan():
    with printers.locked():
        layout = system_layout()
        with mounted_top(layout, writable=False) as top:
            store = Store(top, layout)
            store.check_active()
            store.check_nested()
