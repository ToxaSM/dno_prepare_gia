"""Discovery, recipes and CUPS queue management for MOS Desktop 12."""

from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
import contextlib
import fcntl
import json
import ipaddress
import os
import re
import subprocess
import tempfile
import time


WIKI = 'https://it-help-school.ru/'
CATEGORY = WIKI + 'Категория:Принтеры_МФУ_и_сканеры'
NETWORK = WIKI + 'Подключение_принтеров_по_сети_и_через_USB'
LOCK = '/run/dno-prepare-gia.lock'
PATH = '/usr/sbin:/usr/bin:/sbin:/bin'
IPP = {'ipp', 'ipps'}
BACKENDS = IPP | {'usb', 'hp', 'dnssd', 'socket', 'lpd'}
USB_VENDORS = {'03f0': 'HP', '04a9': 'Canon', '04b8': 'Epson', '04f9': 'Brother',
               '04da': 'Panasonic', '0924': 'Xerox', '0482': 'Kyocera', '232b': 'Pantum',
               '04e8': 'Samsung', '05ca': 'Ricoh'}


@dataclass
class Device:
    name: str
    model: str
    uri: str = ''
    uuid: str = ''
    service: str = ''
    device_id: str = ''
    serial: str = ''
    usb: bool = False
    aliases: list = field(default_factory=list)
    queue: str = ''


@dataclass(frozen=True)
class Recipe:
    url: str = CATEGORY
    packages: tuple = ()
    note: str = ''
    driver_hint: str = ''


def recipe(device):
    model = compact(device.model + ' ' + device.name)
    if m402dne(device):
        return Recipe(WIKI + 'Категория:HP', note='Подключите принтер по USB. Драйвер — Generic PostScript Printer.',
                      driver_hint='genericpostscript')
    if 'brother' in model:
        packages = ('printer-driver-brlaser', 'mupdf') if 'hl5240' in model else ('printer-driver-brlaser',)
        return Recipe(WIKI + 'Brother', packages, 'Для USB используется драйвер для конкретной модели из CUPS.')
    if 'pantum' in model:
        return Recipe(WIKI + 'Pantum', ('cups-drivers-pantum',),
                      'Сначала попробуйте IPP. Пакет Pantum нужен, если бездрайверная печать недоступна.')
    if 'kyocera' in model:
        return Recipe(WIKI + 'Kyocera', ('rastertokpsl-re',), 'Для поддерживаемых моделей предпочтителен IPP.')
    if 'katusha' in model or 'катюша' in model:
        packages = ('cups-drivers-katusham247',) if 'm247' in model or 'м247' in model else ()
        return Recipe(WIKI + 'Категория:Катюша', packages)
    if 'panasonic' in model:
        return Recipe(WIKI + 'Panasonic', ('mccgdi',))
    if 'xerox' in model:
        if any(number in model for number in ('workcentre3210', 'workcentre3220', 'workcentre5222')):
            return Recipe(WIKI + 'Категория:Xerox', driver_hint='samsungml1250')
        if 'workcentre3335' in model and device.usb:
            return Recipe(WIKI + 'Категория:Xerox', driver_hint='genericpcllaser')
        return Recipe(WIKI + 'Категория:Xerox')
    if re.search(r'\b(hp|hewlett.packard)\b', device.model + ' ' + device.name, re.I):
        note = 'Некоторым моделям нужен подключаемый модуль HPLIP с отдельным принятием лицензии.'
        if 'p1102' in model or 'laserjet1102' in model:
            note += ' Если устройство определяется как накопитель, проверьте Smart Install по рецепту.'
        return Recipe(WIKI + 'Категория:HP', note=note)
    for vendor, page in {'canon': 'Категория:Canon', 'epson': 'Категория:Epson', 'samsung': 'Категория:Samsung',
                         'ricoh': 'Ricoh_Fujitsu', 'konica': 'Konica', 'lexmark': 'Lexmark',
                         'oki': 'Oki', 'huawei': 'Huawei_оргтехника'}.items():
        if vendor in model:
            return Recipe(WIKI + page)
    return Recipe(NETWORK if scheme(device.uri) in IPP else CATEGORY)


def compact(value):
    return re.sub(r'[\W_]+', '', value.casefold())


def m402dne(device):
    identification = ' '.join((device.model, device.name, device.device_id, unquote(device.uri)))
    return bool(re.search(r'm402[ _-]*dne(?![a-z0-9])', identification, re.I))


def usb_address(device):
    addresses = [device.uri, *device.aliases]
    return next((uri for prefix in ('usb://', 'hp:/usb/') for uri in addresses if uri.lower().startswith(prefix)), '')


def command(*args, timeout=15):
    env = dict(os.environ, PATH=PATH, LC_ALL='C', CUPS_SERVER='/run/cups/cups.sock')
    return subprocess.run(args, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          encoding='utf-8', errors='replace', timeout=timeout)


def scheme(uri):
    return uri.partition(':')[0].lower()


def parsed(uri):
    try:
        return urlsplit(uri)
    except ValueError:
        return urlsplit('')


def service_name(uri):
    host = unquote(parsed(uri).netloc)
    return re.split(r'\._(?:ipp|ipps|pdl-datastream|printer)\._tcp\.', host, maxsplit=1, flags=re.I)[0] if '._tcp.' in host.lower() else ''


def uri_ids(uri):
    if scheme(uri) not in BACKENDS or ('://' not in uri and not uri.startswith('hp:/')):
        return set()
    part = parsed(uri)
    params = {key.casefold(): values[0] for key, values in parse_qs(part.query).items()}
    ids = set()
    if params.get('uuid'):
        ids.add(('uuid', re.sub('^urn:uuid:', '', params['uuid'].lower())))
    service = service_name(uri)
    if service:
        ids.add(('service', service.casefold()))
    elif scheme(uri) in IPP:
        ids.add(('ipp', unquote(part.netloc).lower().rstrip('.'), unquote(part.path).rstrip('/'), part.query))
    else:
        ids.add(('uri', scheme(uri), unquote(part.netloc).casefold(), unquote(part.path).rstrip('/'),
                 tuple(sorted(params.items()))))
    if scheme(uri) in {'usb', 'hp'} and params.get('serial'):
        # HP's hp:/usb backend and CUPS's usb://HP backend report the same serial.
        vendor = compact(part.netloc) if scheme(uri) == 'usb' else 'hp'
        vendor = 'hp' if vendor in {'hp', 'hewlettpackard'} else vendor
        ids.add(('serial', vendor, params['serial']))
    return ids


def identities(device):
    result = set().union(*(uri_ids(uri) for uri in [device.uri, *device.aliases]))
    if device.uuid:
        result.add(('uuid', re.sub('^urn:uuid:', '', device.uuid.lower())))
    if device.service:
        result.add(('service', device.service.casefold()))
    if device.usb and device.serial and not device.uri and device.model:
        result.add(('serial', compact(device.model.split()[0]), device.serial))
    return result


def add_address_aliases(devices):
    addresses_by_host = {}
    for device in devices:
        for uri in [device.uri, *device.aliases]:
            part = parsed(uri)
            if part.scheme not in IPP or not part.hostname or service_name(uri):
                continue
            try:
                port = part.port
            except ValueError:
                continue
            if part.hostname not in addresses_by_host:
                addresses_by_host[part.hostname] = []
                try:
                    result = command('getent', 'ahosts', part.hostname, timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    continue
                addresses = {line.split()[0] for line in result.stdout.splitlines() if line.split()}
                addresses_by_host[part.hostname] = sorted(addresses)
            default_port = 631 if part.scheme == 'ipp' else 443
            hosts = [part.netloc.rsplit(':', 1)[0] if port else part.netloc]
            for address in addresses_by_host[part.hostname]:
                try:
                    ip = ipaddress.ip_address(address)
                except ValueError:
                    continue
                hosts.append(f'[{ip}]' if ip.version == 6 else str(ip))
            for host in hosts:
                if port is None or port == default_port:
                    device.aliases.append(part._replace(netloc=host).geturl())
                device.aliases.append(part._replace(netloc=f'{host}:{port or default_port}').geturl())
        device.aliases = list(dict.fromkeys(alias for alias in device.aliases if alias != device.uri))


def attach_legacy_network_aliases(devices):
    for device in list(devices):
        if scheme(device.uri) not in {'socket', 'lpd'}:
            continue
        hostname = parsed(device.uri).hostname
        matches = [other for other in devices if not other.usb and scheme(other.uri) in IPP and hostname and
                   model_key(other.model) == model_key(device.model) and
                   any(parsed(uri).hostname == hostname for uri in [other.uri, *other.aliases])]
        if len(matches) == 1:
            matches[0].aliases.append(device.uri)
            devices.remove(device)


def queue_rows():
    result = command('lpstat', '-v')
    if result.returncode and 'No destinations added.' not in result.stderr:
        raise RuntimeError(result.stderr.strip() or 'Не удалось прочитать очереди CUPS.')
    rows = dict(re.findall(r'^device for ([^:]+):\s+(\S+)', result.stdout, re.M))
    statuses = command('lpstat', '-l', '-e')
    if statuses.returncode:
        raise RuntimeError(statuses.stderr.strip() or 'Не удалось проверить типы очередей CUPS.')
    temporary = {fields[0] for fields in map(str.split, statuses.stdout.splitlines())
                 if len(fields) >= 2 and fields[1] != 'permanent'}
    return {name: uri for name, uri in rows.items() if name not in temporary}, set(rows) | temporary


def sysfs_usb():
    def read(path):
        try:
            return path.read_text(encoding='utf-8', errors='replace').strip()
        except OSError:
            return ''

    devices = []
    for port in Path('/sys/bus/usb/devices').glob('*'):
        if not any(read(interface / 'bInterfaceClass') == '07' for interface in port.glob(port.name + ':*')):
            continue
        vendor = read(port / 'manufacturer') or USB_VENDORS.get(read(port / 'idVendor'), '')
        product = read(port / 'product') or read(port / 'idProduct')
        model = product if compact(product).startswith(compact(vendor)) else f'{vendor} {product}'.strip()
        if model:
            devices.append(Device(model, model, serial=read(port / 'serial'), usb=True))
    return devices


def ipp_devices():
    result = command('ippfind', '-T', '3', '_ipp._tcp', '_ipps._tcp', '--exec', '/usr/bin/printf',
                     '%s\t%s\t%s\t%s\n', '{service_uri}', '{service_name}', '{txt_ty}', '{txt_uuid}', ';', timeout=8)
    devices = []
    for line in result.stdout.splitlines():
        fields = line.split('\t')
        if len(fields) == 4 and scheme(fields[0]) in IPP:
            uri, name, model, uuid = fields
            local = parsed(uri).hostname in {'localhost', '127.0.0.1', '::1'}
            devices.append(Device(name or uri, model or name, uri, uuid, name, usb=local))
    if result.returncode not in (0, 1):
        raise RuntimeError(result.stderr.strip() or 'Поиск IPP-принтеров завершился с ошибкой.')
    return sorted(devices, key=lambda device: scheme(device.uri) != 'ipps')


def backend_devices():
    result = command('lpinfo', '-l', '-v', timeout=25)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or 'Не удалось прочитать устройства CUPS.')
    devices = []
    for block in re.split(r'^Device: uri = ', result.stdout, flags=re.M)[1:]:
        uri, _, tail = block.partition('\n')
        if scheme(uri) not in BACKENDS or ':' not in uri:
            continue
        attrs = dict(re.findall(r'^\s+([\w-]+) = (.*)$', tail, re.M))
        name = attrs.get('info', uri)
        model = attrs.get('make-and-model', '')
        manufacturer_id = attrs.get('device-id', '')
        serial = parse_qs(parsed(uri).query).get('serial', [''])[0]
        devices.append(Device(name, model if model and model.casefold() != 'unknown' else name, uri,
                              service=service_name(uri), device_id=manufacturer_id, serial=serial,
                              usb=scheme(uri) == 'usb' or uri.startswith('hp:/usb/')))
    return devices


def merge_devices(devices):
    merged = []
    for device in devices:
        ids = identities(device)
        same = [other for other in merged if identities(other) & ids]
        primary = same[0] if same else device
        if not same:
            merged.append(primary)
        for alias in [device, *same[1:]]:
            if alias is primary:
                continue
            if m402dne(alias) and not m402dne(primary):
                primary.model = 'HP LaserJet Pro M402dne'
            primary.aliases.extend([alias.uri, *alias.aliases])
            primary.device_id = primary.device_id or alias.device_id
            primary.serial = primary.serial or alias.serial
            primary.uuid = primary.uuid or alias.uuid
            primary.usb = primary.usb or alias.usb
            if alias in merged:
                merged.remove(alias)
    return merged


def model_key(value):
    value = re.sub(r'\s*\((?:driverless|[a-f0-9]{6})\)\s*$', '', value, flags=re.I)
    return re.sub(r'^hewlettpackard(?:hp)?', 'hp', compact(value))


def discover(privileged=False):
    warnings = []
    devices = []
    for source in ([ipp_devices, backend_devices] if privileged else [ipp_devices]):
        try:
            devices.extend(source())
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            warnings.append(str(exc))
    devices = merge_devices(devices)
    add_address_aliases(devices)
    attach_legacy_network_aliases(devices)
    for usb in sysfs_usb():
        matches = [device for device in devices if device.usb and
                   (usb.serial and usb.serial == device.serial or model_key(usb.model) == model_key(device.model))]
        if len(matches) == 1:
            matches[0].usb = True
            matches[0].serial = matches[0].serial or usb.serial
        elif not matches:
            devices.append(usb)
    for device in devices:
        if m402dne(device):
            address = usb_address(device)
            if address and address != device.uri:
                device.aliases = [uri for uri in [device.uri, *device.aliases] if uri and uri != address]
                device.uri = address
    mark_configured(devices)
    return devices, warnings


def mark_configured(devices):
    queues, _ = queue_rows()
    for device in devices:
        ids = identities(device)
        device.queue = next((name for name, uri in queues.items() if ids & uri_ids(uri)
                             and (not m402dne(device) or uri.lower().startswith(('usb://', 'hp:/usb/')))), '')


def drivers():
    result = command('lpinfo', '-m', timeout=30)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or 'Каталог драйверов CUPS недоступен.')
    return [tuple(line.split(None, 1)) for line in result.stdout.splitlines() if len(line.split(None, 1)) == 2]


def choose_driver(device, available):
    if m402dne(device):
        if not usb_address(device):
            return ''
        preferred = 'drv:///sample.drv/generic.ppd'
        return next((name for name, _ in available if name == preferred),
                    next((name for name, title in available if title.casefold() == 'generic postscript printer'), ''))
    if scheme(device.uri) in IPP:
        return 'everywhere'
    profile = recipe(device)
    model = model_key(device.model)
    if profile.driver_hint:
        return next((name for name, title in available if profile.driver_hint in compact(title)), '')
    pattern = re.compile(r'(?<![a-z0-9])' + r'[^a-z0-9]*'.join(map(re.escape, model)) + r'(?![a-z0-9])')
    matching = [(name, label) for name, label in available if model and
                pattern.search(label.lower().replace('hewlett-packard', 'hp'))]
    if matching:
        matching.sort(key=lambda pair: ('brlaser' not in pair[0].lower(), 'recommended' not in pair[1].lower()))
        return matching[0][0]
    languages = re.search(r'(?:^|;)CMD:([^;]*)', device.device_id, re.I)
    if languages:
        advertised = {compact(item) for item in languages[1].split(',')}
        driver = 'generic.ppd' if {'ps', 'postscript'} & advertised else 'generpcl.ppd' if 'pcl' in advertised else ''
        if driver:
            return next((name for name, _ in available if name.endswith('/' + driver)), '')
    return ''


@contextlib.contextmanager
def locked(timeout=0):
    with open(LOCK, 'a') as file:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError('Подготовка или настройка принтера уже выполняется.') from exc
                time.sleep(min(0.1, remaining))
        yield


def resolve_selected(selected, devices):
    ids = identities(selected)
    matches = [device for device in devices if ids & identities(device)]
    if not matches and selected.usb and (not selected.uri or selected.serial):
        matches = [device for device in devices if device.usb and
                   (selected.serial == device.serial if selected.serial else model_key(device.model) == model_key(selected.model))]
    if len(matches) != 1:
        raise RuntimeError('Устройство отключено или обнаружено несколько совпадений. Обновите список.')
    return matches[0]


def install(selected, make_default):
    with locked():
        devices, warnings = discover(privileged=True)
        device = resolve_selected(selected, devices)
        if m402dne(selected) or m402dne(device):
            device.model = 'HP LaserJet Pro M402dne'
            device.uri = usb_address(device)
            if not device.uri:
                raise RuntimeError('Для HP LaserJet Pro M402dne нужен USB-адрес CUPS. Подключите USB-кабель и повторите поиск.')
        if device.queue:
            print(f'Очередь {device.queue} уже существует.', flush=True)
            if make_default:
                checked('lpadmin', '-d', device.queue)
            return device.queue
        profile = recipe(device)
        if profile.packages and scheme(device.uri) not in IPP:
            missing = [pkg for pkg in profile.packages if command('rpm', '-q', pkg).returncode]
            if missing:
                print('Установка из репозиториев МОС: ' + ', '.join(missing), flush=True)
                subprocess.run(['/usr/bin/dnf', '-y', 'install', *missing], check=True, stdin=subprocess.DEVNULL)
                devices, warnings = discover(privileged=True)
                device = resolve_selected(selected, devices)
                if device.queue:
                    print(f'Создана очередь {device.queue}.', flush=True)
                    if make_default:
                        checked('lpadmin', '-d', device.queue)
                    return device.queue
        if not device.uri:
            detail = ' '.join(warnings)
            raise RuntimeError(f'CUPS не предоставил адрес устройства. Переподключите его и выполните поиск. {detail}'.strip())
        if scheme(device.uri) in IPP:
            driver = 'everywhere'
        else:
            driver = choose_driver(device, drivers())
        if not driver:
            raise RuntimeError('Совместимый драйвер не найден. Откройте рецепт или выберите драйвер в параметрах печати.')
        queues, occupied = queue_rows()
        ids = identities(device)
        existing = next((name for name, uri in queues.items() if ids & uri_ids(uri)
                         and (not m402dne(device) or uri.lower().startswith(('usb://', 'hp:/usb/')))), '')
        if existing:
            print(f'Очередь {existing} уже существует.', flush=True)
            if make_default:
                checked('lpadmin', '-d', existing)
            return existing
        base = re.sub('[^A-Za-z0-9_-]+', '_', device.name).strip('_-')[:70] or 'Printer'
        queue = base
        suffix = 2
        occupied = {name.lower() for name in occupied}
        while queue.lower() in occupied:
            queue = f'{base}_{suffix}'
            suffix += 1
        print(f'Создание очереди {queue}. Драйвер: {driver}', flush=True)
        checked('lpadmin', '-p', queue, '-E', '-v', device.uri, '-m', driver,
                '-D', device.name, '-o', 'printer-is-shared=false', timeout=50)
        if queue not in queue_rows()[0]:
            raise RuntimeError(f'CUPS не подтвердил постоянную очередь {queue}. Проверьте параметры печати.')
        print(f'Постоянная очередь {queue} создана.', flush=True)
        if make_default:
            checked('lpadmin', '-d', queue)
            print(f'{queue} назначен системным принтером по умолчанию.', flush=True)
        return queue


def test_page(queue):
    if not isinstance(queue, str) or queue not in queue_rows()[0]:
        raise ValueError('Выберите постоянную очередь печати CUPS.')
    standard = Path('/usr/share/cups/data/default-testpage.pdf')
    if standard.is_file():
        return checked('lp', '-d', queue, '-n', '1', '-t', 'DNO IT test page', '--', str(standard)).strip()
    with tempfile.NamedTemporaryFile(suffix='.txt') as page:
        page.write(b'DNO IT - Test page\n\nGIA workstation printer setup\n')
        page.flush()
        return checked('lp', '-d', queue, '-n', '1', '-t', 'DNO IT test page', '--', page.name).strip()


def checked(*args, timeout=15):
    result = command(*args, timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f'{args[0]}: код {result.returncode}')
    return result.stdout


def discovery_json(privileged=False):
    devices, warnings = discover(privileged)
    return json.dumps({'devices': [asdict(device) for device in devices], 'warnings': warnings}, ensure_ascii=False)
