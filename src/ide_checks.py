"""Local smoke tests using example programs and a private X11 display."""

from calendar import monthrange
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
import time
from typing import NamedTuple
from xml.etree import ElementTree

import exam_software
import printers


COMMON = ('GNU C/C++', 'Python 3.11', 'Компилятор КуМир', 'Компилятор PascalABC.NET', 'КуМир', 'PascalABC.NET',
          'Code::Blocks', 'Python IDLE', 'PyCharm', 'Wing IDE')
PROFILES = {'koge': COMMON + ('BASIC-256',), 'kege': COMMON + ('Java 11', '.NET 10', 'VS Code', 'Расширения VS Code', 'Eclipse')}
MARKER = 'GIA_OK'
NEEDS_FIRST_RUN = 'first-run-required'
JAVA_SOURCE = 'class GiaCheck { public static void main(String[] args) { System.out.println("GIA_OK"); } }'
GRAPHICAL = ('КуМир', 'PascalABC.NET', 'Code::Blocks', 'Python IDLE', 'PyCharm', 'Wing IDE', 'BASIC-256', 'VS Code', 'Eclipse')
CANCELLATION_CHECK = ContextVar('ide_cancellation_check', default=None)


class IdeSetupRequired(RuntimeError):
    pass


class CheckCancelled(Exception):
    pass


def check_cancelled():
    cancelled = CANCELLATION_CHECK.get()
    if cancelled is not None and cancelled():
        raise CheckCancelled


class EnvironmentResult(NamedTuple):
    versions: tuple
    checked_at: datetime
    state: object
    detail: str

    def outdated(self, today):
        checked = self.checked_at.astimezone().date()
        if today <= checked:
            return False
        year = checked.year + (checked.month == 12)
        month = checked.month % 12 + 1
        return today > checked.replace(year=year, month=month, day=min(checked.day, monthrange(year, month)[1]))


def read_history(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('results'), dict):
        return {}
    results = {}
    for name, record in data['results'].items():
        if not isinstance(record, dict):
            continue
        versions = record.get('versions')
        state, detail = record.get('state'), record.get('detail')
        if (not isinstance(versions, list) or not all(isinstance(version, str) for version in versions)
                or (type(state) is not bool and state != NEEDS_FIRST_RUN) or not isinstance(detail, str)):
            continue
        try:
            checked_at = datetime.fromisoformat(record['checked_at'])
        except (KeyError, TypeError, ValueError):
            continue
        if checked_at.tzinfo is not None:
            results[name] = EnvironmentResult(tuple(versions), checked_at, state, detail)
    return results


def save_history(path, updates):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a', encoding='utf-8') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            results = read_history(path)
        except ValueError:
            results = {}
        for name, record in updates.items():
            if name not in results or results[name].checked_at <= record.checked_at:
                results[name] = record
        data = {name: dict(record._asdict(), checked_at=record.checked_at.isoformat()) for name, record in results.items()}
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, prefix='.ide-checks-', delete=False) as output:
            temporary = Path(output.name)
            try:
                json.dump({'version': 1, 'results': data}, output, ensure_ascii=False)
                output.close()
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)


def stop(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def run(args, directory, env, timeout=12):
    check_cancelled()
    with subprocess.Popen(args, cwd=directory, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
                          start_new_session=True) as process:
        try:
            deadline = time.monotonic() + timeout
            while True:
                check_cancelled()
                remaining = deadline - time.monotonic()
                interval = min(0.25, remaining) if CANCELLATION_CHECK.get() is not None else remaining
                try:
                    output, _ = process.communicate(timeout=max(0, interval))
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        raise RuntimeError(f'{Path(args[0]).name}: превышено время ожидания.') from None
                else:
                    break
        finally:
            stop(process)
        if process.returncode:
            lines = [line.strip() for line in output.splitlines() if line.strip()]
            detail = next((line for line in lines if re.search(r'error|exception|ошибк', line, re.I)), '') or (lines[-1] if lines else '')
            raise RuntimeError(f'{Path(args[0]).name}: код {process.returncode}. {detail[:180]}')
    return output


def require_marker(output):
    if MARKER not in output.split():
        raise RuntimeError('Тестовая программа не вернула ожидаемый результат.')


def java_tools(command=printers.checked):
    files = command('rpm', '-ql', 'java-11-openjdk-devel').splitlines()
    java_home = next((Path(file).parent for file in files if file.startswith('/usr/lib/jvm/')
                      and file.endswith('/bin/javac') and Path(file).is_file()), None)
    if java_home is None or not (java_home / 'java').is_file():
        raise RuntimeError('Исполняемые файлы OpenJDK 11 не найдены.')
    return java_home


def compiler_tests(work, env):
    def write(name, contents):
        (work / name).write_text(contents, encoding='utf-8')

    def check(args, timeout=12):
        return run(args, work, env, timeout=timeout)

    def cpp():
        source = '#include <stdio.h>\nint main(void) { puts("GIA_OK"); return 0; }\n'
        for compiler, extension in (('gcc', 'c'), ('g++', 'cpp')):
            write(f'check.{extension}', source)
            check([compiler, f'check.{extension}', '-o', 'check-' + extension])
            require_marker(check(['./check-' + extension]))

    def python():
        write('check.py', 'from idlelib import pyshell\nprint("GIA_OK")\n')
        require_marker(check(['/usr/libexec/python3.11', 'check.py']))

    def kumir():
        write('check.kum', 'алг\nнач\nвывод "GIA_OK", нс\nкон\n')
        check(['kumir2-bc', '--encoding=UTF-8', '--out=check.kod', 'check.kum'])
        require_marker(check(['kumir2-run', '--pipe', 'check.kod']))

    def pascal():
        write('check.pas', "begin\n  writeln('GIA_OK');\nend.\n")
        check(['pabcnetc', str(work / 'check.pas')], timeout=15)
        require_marker(check(['mono', str(work / 'check.exe')]))

    def java():
        binary = java_tools(lambda *args: check(args))
        write('GiaCheck.java', JAVA_SOURCE)
        check([str(binary / 'javac'), 'GiaCheck.java'])
        require_marker(check([str(binary / 'java'), '-cp', '.', 'GiaCheck']))

    def dotnet():
        (work / 'offline').mkdir()
        check(['dotnet', 'new', 'console', '--framework', 'net10.0', '--no-restore', '-o', 'cs'], timeout=20)
        write('cs/Program.cs', 'System.Console.WriteLine("GIA_OK");\n')
        check(['dotnet', 'restore', 'cs', '--source', str(work / 'offline'), '-p:NuGetAudit=false'], timeout=20)
        require_marker(check(['dotnet', 'run', '--project', 'cs', '--no-restore'], timeout=20))

    return {'GNU C/C++': cpp, 'Python 3.11': python, 'Компилятор КуМир': kumir, 'Компилятор PascalABC.NET': pascal,
            'Java 11': java, '.NET 10': dotnet}


@contextmanager
def virtual_display(work, env):
    if any(not shutil.which(tool, path=printers.PATH) for tool in ('Xvfb', 'xwininfo', 'xauth')):
        raise RuntimeError('Для проверки окон требуются x11-server-xvfb, xwininfo и xauth.')
    auth = work / 'Xauthority'
    auth.touch(mode=0o600)
    occupied = Path('/tmp/.X11-unix')
    number = next((n for n in range(128, 512) if not (occupied / f'X{n}').exists() and not Path(f'/tmp/.X{n}-lock').exists()), None)
    if number is None:
        raise RuntimeError('Нет свободного виртуального экрана.')
    display = f':{number}'
    run(['xauth', '-f', str(auth), 'add', display, 'MIT-MAGIC-COOKIE-1', secrets.token_hex(16)], work, env)
    server = subprocess.Popen(['Xvfb', display, '-screen', '0', '1280x900x24', '-auth', str(auth), '-nolisten', 'tcp',
                               '-noreset'],
                              cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, start_new_session=True)
    display_env = dict(env, DISPLAY=display, XAUTHORITY=str(auth), QT_QPA_PLATFORM='xcb', GDK_BACKEND='x11',
                       XDG_SESSION_TYPE='x11')
    try:
        for _ in range(18):
            if server.poll() is not None:
                break
            try:
                run(['xwininfo', '-root'], work, display_env, timeout=1)
            except RuntimeError:
                time.sleep(0.2)
            else:
                yield display_env
                return
        raise RuntimeError('Не удалось открыть изолированный экран Xvfb.')
    finally:
        stop(server)


def probe_window(args, title, work, env, result=None, keys=None, timeout=25):
    check_cancelled()
    result_paths = (result,) if isinstance(result, Path) else (result or ())
    with tempfile.TemporaryFile(mode='w+', encoding='utf-8') as trace:
        process = subprocess.Popen(args, cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=trace,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        seen = []
        answered = False
        dismissed_dictionary = False
        opened = None
        key_times = []
        try:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                check_cancelled()
                try:
                    windows = run(['xwininfo', '-root', '-tree'], work, env, timeout=2)
                except RuntimeError as error:
                    if 'Bad Drawable' not in str(error):
                        raise
                    time.sleep(0.25)
                    continue
                for line in windows.splitlines():
                    window = re.search(r'^\s*(0x[\da-f]+)\s+"([^"]+)".*?\s+(\d+)x(\d+)', line)
                    if not window:
                        continue
                    name = window[2]
                    if int(window[3]) < 250 or int(window[4]) < 140:
                        continue
                    if name not in seen:
                        seen.append(name)
                    first_run = args[0] == 'codeblocks' and name == 'Compilers auto-detection' and not answered
                    dictionary = args[0] == 'codeblocks' and name == 'Dictionaries needed!' and not dismissed_dictionary
                    license_dialog = re.search(r'License Agreement|User Agreement|Лицензионное соглашение', name, re.I)
                    expected = re.search(title, name, re.I) and not re.search(r'error|ошибк|fatal|privacy policy', name, re.I)
                    if first_run or dictionary or expected or license_dialog:
                        try:
                            info = run(['xwininfo', '-id', window[1]], work, env, timeout=2)
                        except RuntimeError:
                            # Applications can destroy splash screens or modal windows after the tree is read.
                            continue
                        if 'Map State: IsViewable' in info:
                            if license_dialog:
                                raise IdeSetupRequired('Среда ожидает принятия лицензионного соглашения. Откройте её в обычном сеансе и завершите первый запуск.')
                            if first_run or dictionary:
                                try:
                                    send_keys(window[1], ('Escape' if dictionary else 'Return',), work, env)
                                except RuntimeError:
                                    continue
                                answered |= first_run
                                dismissed_dictionary |= dictionary
                                continue
                            if not result_paths:
                                return
                            now = time.monotonic()
                            if opened is None:
                                opened = now
                            available = [path for path in result_paths if path.is_file() and path.stat().st_size]
                            if len(available) == len(result_paths):
                                for path in available:
                                    require_marker(path.read_text(encoding='utf-8'))
                                return
                            if (keys and not available and now - opened >= 1.5 and len(key_times) < 3
                                    and (not key_times or now - key_times[-1] >= 4)):
                                send_keys(window[1], keys, work, env)
                                key_times.append(now)
                if process.poll() is not None:
                    break
                time.sleep(0.35)
            trace.seek(0)
            detail = next((line.strip() for line in reversed(trace.read().splitlines()) if line.strip()), '')
            windows = ' Окна: ' + ', '.join(seen[:5]) if seen else ''
            issue = 'Рабочее окно открыто, результат выполнения кода не получен.' if opened else 'Рабочее окно не подтверждено.'
            if opened and len(result_paths) > 1:
                missing = ', '.join(path.stem for path in result_paths if not path.is_file() or not path.stat().st_size)
                issue += f' Без результата: {missing}.'
            raise RuntimeError((issue + windows + ' ' + detail[:160]).strip())
        finally:
            stop(process)


def send_keys(window, keys, work, env):
    # Xvfb uses a private cookie and the window ID comes from that display.
    code = '''import ctypes as c
import sys
x11 = c.CDLL('libX11.so.6')
xtst = c.CDLL('libXtst.so.6')
x11.XOpenDisplay.argtypes = [c.c_char_p]
x11.XOpenDisplay.restype = c.c_void_p
display = x11.XOpenDisplay(None)
if not display:
    sys.exit(1)
x11.XSetInputFocus.argtypes = [c.c_void_p, c.c_ulong, c.c_int, c.c_ulong]
x11.XRaiseWindow.argtypes = [c.c_void_p, c.c_ulong]
x11.XStringToKeysym.argtypes = [c.c_char_p]
x11.XStringToKeysym.restype = c.c_ulong
x11.XKeysymToKeycode.argtypes = [c.c_void_p, c.c_ulong]
xtst.XTestFakeKeyEvent.argtypes = [c.c_void_p, c.c_uint, c.c_int, c.c_ulong]
x11.XSync.argtypes = [c.c_void_p, c.c_int]
x11.XCloseDisplay.argtypes = [c.c_void_p]
window = int(sys.argv[1], 16)
x11.XRaiseWindow(display, window)
x11.XSetInputFocus(display, window, 2, 0)
keys = [x11.XKeysymToKeycode(display, x11.XStringToKeysym(name.encode())) for name in sys.argv[2:]]
if not all(keys):
    sys.exit(2)
for key in keys:
    xtst.XTestFakeKeyEvent(display, key, 1, 0)
for key in reversed(keys):
    xtst.XTestFakeKeyEvent(display, key, 0, 0)
x11.XSync(display, 0)
x11.XCloseDisplay(display)
'''
    run(['/usr/bin/python3', '-c', code, window, *keys], work, env, timeout=4)


def eclipse_launcher():
    directory = exam_software.eclipse_directory()
    if directory == exam_software.RPM_ECLIPSE:
        return ['/usr/bin/eclipse-ide']
    if directory == exam_software.ECLIPSE_APP:
        return [str(directory / 'eclipse')]
    if directory is not None:
        return [str(directory / 'eclipse'), '-vm', str(java_tools() / 'java')]
    return ['eclipse']


def launch_command(name):
    commands = {'КуМир': 'kumir2-ide', 'PascalABC.NET': 'PascalABCNETLinux',
                'Code::Blocks': 'codeblocks', 'Python IDLE': 'idle3.11',
                'PyCharm': '/opt/pycharm-community/bin/pycharm.sh', 'Wing IDE': 'wing-101',
                'BASIC-256': 'basic256', 'VS Code': 'code'}
    if name == 'Eclipse':
        return eclipse_launcher()
    return [commands[name]]


def eclipse_command(work):
    return [*eclipse_launcher(), '-nosplash', '-data', str(work / 'eclipse-workspace')]


def native_result(source, result):
    source.write_text(f'''#include <stdio.h>
int main(void) {{
  FILE *result = fopen({json.dumps(str(result))}, "w");
  if (!result) return 1;
  fputs("GIA_OK", result);
  return fclose(result);
}}
''', encoding='utf-8')


def codeblocks_project(work, env):
    project = work / 'codeblocks'
    project.mkdir()
    result = project / 'result.txt'
    native_result(project / 'check.c', result)
    manifest = project / 'check.cbp'
    manifest.write_text('''<CodeBlocks_project_file>
  <FileVersion major="1" minor="6"/>
  <Project>
    <Option title="GIA check"/>
    <Option compiler="gcc"/>
    <Build>
      <Target title="Debug">
        <Option output="check" prefix_auto="0" extension_auto="0"/>
        <Option object_output="obj"/>
        <Option type="0"/>
        <Option compiler="gcc"/>
      </Target>
    </Build>
    <Unit filename="check.c"><Option compilerVar="CC"/></Unit>
  </Project>
</CodeBlocks_project_file>
''', encoding='utf-8')
    probe_window(['codeblocks', '--no-splash-screen', str(manifest)], r'GIA check.*Code::Blocks',
                 project, dict(env, BROWSER='/usr/bin/true'), result, ('F9',))


def eclipse_compile(work, env):
    directory = exam_software.eclipse_directory()
    if directory is not None:
        plugins = directory / 'plugins'
        candidates = sorted(plugins.glob('org.eclipse.jdt.core.compiler.batch_*.jar'))
        candidates.extend(sorted(plugins.glob('org.eclipse.jdt.core_*.jar')))
    else:
        candidates = [Path(file) for package in ('eclipse-jdt', 'eclipse-jdt-core')
                      for file in printers.command('rpm', '-ql', package).stdout.splitlines()
                      if Path(file).name.startswith('org.eclipse.jdt.core_') and file.endswith('.jar')]
    jar = next((path for path in candidates if path.is_file()), None)
    if jar is None:
        raise RuntimeError('Компилятор Eclipse JDT не найден.')
    project = work / 'eclipse-test'
    project.mkdir()
    (project / 'GiaCheck.java').write_text(JAVA_SOURCE, encoding='utf-8')
    java = str(java_tools(lambda *args: run(args, work, env)) / 'java')
    compiler_java = exam_software.eclipse_bundled_java(directory) if directory is not None else None
    target = ['--release', '11'] if compiler_java else ['-11']
    run([str(compiler_java or java), '-jar', str(jar), *target, '-proc:none', 'GiaCheck.java'], project, env)
    require_marker(run([java, '-cp', '.', 'GiaCheck'], project, env))


def vscode_execution(work, project, display):
    settings = project / '.vscode'
    settings.mkdir()
    cpp_source = project / 'gia_check.cpp'
    cpp_result, cs_result = project / 'C++.txt', project / 'C#.txt'
    native_result(cpp_source, cpp_result)
    binary = str(project / 'gia-check')
    cs = project / 'dotnet'
    cs.mkdir()
    offline = cs / 'offline'
    offline.mkdir()
    csproj = cs / 'GiaCheck.csproj'
    csproj.write_text('''<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <TargetFramework>net10.0</TargetFramework>
  </PropertyGroup>
</Project>
''', encoding='utf-8')
    (cs / 'Program.cs').write_text(f'System.IO.File.WriteAllText({json.dumps(str(cs_result))}, "GIA_OK");\n', encoding='utf-8')

    def process(label, command, args=(), **options):
        return {'label': label, 'type': 'process', 'command': command, 'args': list(args), 'problemMatcher': [], **options}

    task = {'version': '2.0.0', 'tasks': [
        process('Build C++', 'g++', (str(cpp_source), '-o', binary)),
        process('Run C++', binary, dependsOn='Build C++'),
        process('Restore C#', 'dotnet', ('restore', str(csproj), '--source', str(offline), '-p:NuGetAudit=false')),
        process('Run C#', 'dotnet', ('run', '--project', str(csproj), '--no-restore'), dependsOn='Restore C#'),
        {'label': 'GIA check', 'dependsOn': ['Run C++', 'Run C#'], 'dependsOrder': 'sequence',
         'group': {'kind': 'build', 'isDefault': True}, 'problemMatcher': []},
    ]}
    (settings / 'tasks.json').write_text(json.dumps(task), encoding='utf-8')
    command = ['code', '--user-data-dir', str(work / 'vscode'), '--extensions-dir', str(work / 'extensions'),
               '--disable-workspace-trust', '--skip-welcome', '--skip-release-notes', str(project), str(cpp_source)]
    probe_window(command, r'Visual Studio Code', project, display, (cpp_result, cs_result),
                 ('Control_L', 'Shift_L', 'b'), timeout=65)


def editor_execution(name, work, display, cli):
    if name in {'КуМир', 'PascalABC.NET', 'Code::Blocks', 'Eclipse'}:
        if name == 'КуМир':
            cli['Компилятор КуМир']()
            probe_window(['kumir2-ide', str(work / 'check.kum')], r'КуМир|Kumir', work, display)
            return 'Рабочее окно открыто. Тестовый код выполнен инструментами КуМир.'
        if name == 'PascalABC.NET':
            cli['Компилятор PascalABC.NET']()
            probe_window(['PascalABCNETLinux', str(work / 'check.pas')], r'PascalABC', work, display)
            return 'Рабочее окно открыто. Код собран PascalABC.NET и выполнен в Mono.'
        if name == 'Code::Blocks':
            codeblocks_project(work, display)
            return 'Рабочее окно открыто. Проект собран Code::Blocks, программа выполнена.'
        probe_window(eclipse_command(work), r'Eclipse', work, display)
        eclipse_compile(work, display)
        return 'Рабочее окно открыто. Код собран компилятором Eclipse JDT и выполнен в Java.'

    project = work / name
    project.mkdir()
    result = project / 'result.txt'
    if name == 'BASIC-256':
        basic = project / 'gia_check.kbs'
        basic.write_text(f'open 0, "{result}"\nwriteline 0, "GIA_OK"\nclose 0\n', encoding='utf-8')
        probe_window(['basic256', '-r', str(basic)], r'BASIC.?256', project, display, result)
        return 'Тестовый код BASIC выполнен в среде.'
    if name == 'VS Code':
        vscode_execution(work, project, display)
        return 'Задачи VS Code собрали и выполнили тестовые программы C++ и C#.'
    source = project / 'gia_check.py'
    source.write_text(f'from pathlib import Path\nPath({str(result)!r}).write_text("GIA_OK", encoding="utf-8")\n', encoding='utf-8')
    if name == 'Python IDLE':
        probe_window(['idle3.11', '-t', 'GIA IDLE', '-r', str(source)], r'GIA IDLE|IDLE Shell', project, display, result)
    elif name == 'Wing IDE':
        probe_window(wing_test_command(Path.home(), work, source), r'Wing.*gia_check|gia_check.*Wing',
                     project, display, result, ('F5',))
    elif name == 'PyCharm':
        pycharm_execution(work, project, source, result, display)
    return 'Рабочее окно открыто, тестовый код выполнен в среде.'


def wing_test_command(home, work, source):
    binary = shutil.which('wing-101', path=printers.PATH)
    if not binary:
        raise RuntimeError('Не найден исполняемый файл Wing 101.')
    settings = work / 'wing-settings'
    settings.mkdir(parents=True, exist_ok=True)
    version = re.fullmatch(r'wing-?101-(\d+)', Path(binary).resolve().name)
    if version:
        profiles = [home / f'.{prefix}-{version[1]}' for prefix in ('wing101', 'wing-101')]
    else:
        profiles = sorted(home.glob('.wing101-*')) + sorted(home.glob('.wing-101-*'))
    for profile in profiles:
        if profile.is_symlink():
            continue
        records = [path for path in profile.glob('accepted_eula_*') if path.is_file() and not path.is_symlink()]
        if records:
            break
    else:
        profile, records = settings, []

    command = [binary, '--new', f'--settings={profile}', f'--cache={work / "wing-cache"}', str(source)]
    if not records:
        return command
    if not shutil.which('bwrap', path=printers.PATH):
        raise RuntimeError('Для изолированной проверки Wing 101 требуется пакет bubblewrap.')
    for record in records:
        shutil.copyfile(record, settings / record.name)
    # Wing includes the absolute filename in its acceptance checksum.
    return ['bwrap', '--die-with-parent', '--ro-bind', '/', '/', '--dev', '/dev', '--proc', '/proc',
            '--bind', str(work), str(work), '--bind', str(settings), str(profile), '--', *command]


def copy_java_consent(source, target):
    try:
        entries = ElementTree.parse(source).findall('entry')
    except (OSError, ElementTree.ParseError):
        return
    accepted = ElementTree.Element('map', MAP_XML_VERSION='1.0')
    for entry in entries:
        if re.fullmatch(r'([a-z0-9_-]+_)?accepted_version', entry.get('key', '')):
            ElementTree.SubElement(accepted, 'entry', key=entry.attrib['key'], value=entry.get('value', ''))
    if len(accepted):
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('wb') as output:
            output.write(b'<?xml version="1.0" encoding="UTF-8"?>\n'
                         b'<!DOCTYPE map SYSTEM "http://java.sun.com/dtd/preferences.dtd">\n')
            ElementTree.ElementTree(accepted).write(output, encoding='utf-8')


def copy_pycharm_consent(home, work, test_data):
    preferences = Path('.java/.userPrefs/jetbrains')
    # Java FileSystemPreferences encodes node names containing underscores.
    encoded = """_!(!!cg"p!(}!}@"j!(k!|w"w!'8!b!"p!':!e@=="""
    for node in (encoded, 'privacy_policy'):
        relative = preferences / node / 'prefs.xml'
        copy_java_consent(home / relative, work / relative)

    source_data = Path(os.environ.get('XDG_DATA_HOME', ''))
    if not source_data.is_absolute():
        source_data = home / '.local/share'
    relative = Path('JetBrains/consentOptions/accepted')
    source = source_data / relative
    if source.is_file() and not source.is_symlink():
        target = test_data / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def pycharm_execution(work, project, source, result, display):
    copy_pycharm_consent(Path.home(), work, Path(display['XDG_DATA_HOME']))
    config = work / 'pycharm-config'
    options = config / 'options'
    options.mkdir(parents=True)
    application = ElementTree.Element('application')
    trusted_paths = ElementTree.SubElement(application, 'component', name='Trusted.Paths')
    trusted_projects = ElementTree.SubElement(trusted_paths, 'option', name='TRUSTED_PROJECT_PATHS')
    paths = ElementTree.SubElement(trusted_projects, 'map')
    ElementTree.SubElement(paths, 'entry', key=str(project), value='true')
    ElementTree.ElementTree(application).write(options / 'trusted-paths.xml', encoding='utf-8')
    properties = work / 'pycharm.properties'
    properties.write_text(f'idea.config.path={config}\nidea.system.path={work / "pycharm-system"}\n', encoding='utf-8')
    python = '/usr/libexec/python3.11'
    (options / 'jdk.table.xml').write_text(f'''<application><component name="ProjectJdkTable"><jdk version="2">
  <name value="GIA Python"/><type value="Python SDK"/><version value="Python 3.11"/>
  <homePath value="{python}"/><roots><classPath><root type="composite"/></classPath>
  <sourcePath><root type="composite"/></sourcePath></roots><additional/>
</jdk></component></application>
''', encoding='utf-8')
    project_settings = project / '.idea'
    project_settings.mkdir()
    (project_settings / 'misc.xml').write_text('''<project version="4">
  <component name="ProjectRootManager" version="2" project-jdk-name="GIA Python" project-jdk-type="Python SDK"/>
</project>
''', encoding='utf-8')
    (project_settings / 'modules.xml').write_text('''<project version="4">
  <component name="ProjectModuleManager"><modules>
    <module fileurl="file://$PROJECT_DIR$/gia_check.iml" filepath="$PROJECT_DIR$/gia_check.iml"/>
  </modules></component>
</project>
''', encoding='utf-8')
    (project / 'gia_check.iml').write_text('''<module type="PYTHON_MODULE" version="4">
  <component name="NewModuleRootManager">
    <content url="file://$MODULE_DIR$"/>
    <orderEntry type="inheritedJdk"/>
    <orderEntry type="sourceFolder" forTests="false"/>
  </component>
</module>
''', encoding='utf-8')
    (project_settings / 'workspace.xml').write_text(f'''<project version="4">
  <component name="ProjectStartupLocalConfiguration">
    <configurations>
      <configuration id="Python.GIA check" name="GIA check"/>
    </configurations>
  </component>
  <component name="RunManager" selected="Python.GIA check">
    <configuration name="GIA check" type="PythonConfigurationType" factoryName="Python">
      <module name="gia_check"/>
      <option name="SDK_HOME" value="{python}"/>
      <option name="IS_MODULE_SDK" value="false"/>
      <option name="WORKING_DIRECTORY" value="$PROJECT_DIR$"/>
      <option name="SCRIPT_NAME" value="$PROJECT_DIR$/gia_check.py"/>
      <option name="MODULE_MODE" value="false"/>
      <method v="2"/>
    </configuration>
  </component>
</project>
''', encoding='utf-8')
    command = ['/opt/pycharm-community/bin/pycharm.sh', 'nosplash', str(project), str(source)]
    java_options = f'-Duser.home={work} -Djava.util.prefs.userRoot={work}'
    probe_window(command, r'gia_check\.py.*PyCharm|PyCharm.*gia_check\.py', project,
                 dict(display, PYCHARM_PROPERTIES=str(properties), JAVA_TOOL_OPTIONS=java_options),
                 result, timeout=75)


@contextmanager
def scratch_directory():
    directory = tempfile.mkdtemp(prefix='dno-gia-ide-')
    try:
        yield directory
    finally:
        # Do not traverse any mount established by desktop services under a test profile.
        mounted = (line.split()[4] for line in Path('/proc/self/mountinfo').read_text().splitlines())
        if not any(path == directory or path.startswith(directory + '/') for path in mounted):
            shutil.rmtree(directory, ignore_errors=True)


def run_checks(names, report, cancelled=lambda: False):
    scope = CANCELLATION_CHECK.set(cancelled)
    try:
        run_selected_checks(names, report)
    except CheckCancelled:
        pass
    finally:
        CANCELLATION_CHECK.reset(scope)


def run_selected_checks(names, report):
    if not names:
        return
    check_cancelled()
    if os.geteuid() == 0:
        for name in names:
            report(name, None, 'Проверку запуска следует выполнять из рабочего сеанса пользователя.')
        return
    with scratch_directory() as directory:
        work = Path(directory)
        (work / 'tmp').mkdir(mode=0o700)
        (work / 'runtime').mkdir(mode=0o700)
        env = dict(os.environ, PATH=printers.PATH, LC_ALL='C.UTF-8', HOME=directory, XDG_CONFIG_HOME=str(work / 'config'),
                   XDG_CACHE_HOME=str(work / 'cache'), XDG_DATA_HOME=str(work / 'data'), XDG_STATE_HOME=str(work / 'state'),
                   TMPDIR=str(work / 'tmp'), XDG_RUNTIME_DIR=str(work / 'runtime'),
                   DBUS_SESSION_BUS_ADDRESS='unix:path=' + str(work / 'no-session-bus'), GTK_USE_PORTAL='0', QT_USE_PORTAL='0',
                   DOTNET_CLI_HOME=directory, DOTNET_CLI_TELEMETRY_OPTOUT='1', DOTNET_NOLOGO='1',
                   DOTNET_GENERATE_ASPNET_CERTIFICATE='false')
        for key in ('SESSION_MANAGER', 'WAYLAND_DISPLAY', 'DISPLAY', 'XAUTHORITY'):
            env.pop(key, None)
        cli = compiler_tests(work, env)

        def attempt(name, operation, success):
            try:
                operation()
            except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                report(name, False, str(error))
            else:
                report(name, True, success)

        for name in names:
            check_cancelled()
            if name in cli:
                attempt(name, cli[name], 'Тестовая программа успешно выполнена.')
        if 'Расширения VS Code' in names:
            try:
                manifests = run(['rpm', '-ql', 'vscode-exam-extensions'], work, env).splitlines()
                found = all(any('/' + extension + '-' in file and file.endswith('/package.json') and Path(file).is_file()
                                for file in manifests) for extension in exam_software.EXTENSIONS)
                report('Расширения VS Code', found, 'Проверены файлы расширений C# и C/C++ из vscode-exam-extensions.' if found
                       else 'В vscode-exam-extensions отсутствует один или оба файла расширений C# и C/C++.')
            except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                report('Расширения VS Code', False, str(error))
        selected = [name for name in names if name in GRAPHICAL]
        if selected:
            try:
                with virtual_display(work, env) as display:
                    for name in selected:
                        check_cancelled()
                        try:
                            detail = editor_execution(name, work, display, cli)
                        except IdeSetupRequired as error:
                            report(name, NEEDS_FIRST_RUN, str(error))
                        except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                            report(name, False, str(error))
                        else:
                            report(name, True, detail)
            except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                for name in selected:
                    report(name, None, str(error))
