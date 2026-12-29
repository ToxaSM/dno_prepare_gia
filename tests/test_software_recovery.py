import io
import sys
import subprocess
from contextlib import redirect_stdout, nullcontext
from unittest.mock import patch, MagicMock, Mock
import unittest

if sys.platform == 'win32':
    sys.modules.setdefault('fcntl', Mock())
    sys.modules.setdefault('pwd', Mock())
import exam_software as e
import gia_gui as gui
import startup_diagnostics as diag


class TestDownloads(unittest.TestCase):
    def setUp(self):
        self.packages = [e.Package(n, '0', '2023.2', '5', 'x86_64')
                         for n in ('codeblocks', 'pycharm-community', 'basic256')]
        self.good = [self.packages[0], self.packages[2]]
        self.bad = self.packages[1]
        self.line = "[MIRROR] pycharm-community-2023.2-5-rosa2021.1.x86_64.rpm: Downloading successful, but checksum doesn't match."

    def process(self, code, line):
        proc = MagicMock()
        proc.__enter__.return_value = proc
        proc.returncode = code
        proc.stdout = [line + '\n']
        return proc

    def test_isolate_and_retry(self):
        failure = self.process(1, self.line)
        ok = self.process(0, 'Complete!')
        failed = set()
        with patch.object(subprocess, 'Popen', side_effect=[failure, failure, ok, ok]) as run, \
             patch.object(subprocess, 'run', return_value=Mock(returncode=0)) as clean:
            with self.assertRaises(RuntimeError):
                e.install_packages(self.packages, failed)
            self.assertEqual(failed, {self.bad.name})
            self.assertEqual([x.args[0][-1] for x in clean.call_args_list], ['packages', 'metadata'])
            self.assertIn('--refresh', run.call_args_list[1].args[0])
            self.assertEqual(run.call_args_list[2].args[0][-2:], [p.spec() for p in self.good])
            with self.assertRaises(RuntimeError):
                e.install_packages([self.bad], failed)
            self.assertEqual(run.call_count, 3)
            e.install_packages([self.bad], set())
            self.assertEqual(run.call_count, 4)

    def test_recovered_mirror(self):
        with patch.object(subprocess, 'Popen', return_value=self.process(0, self.line)), \
             patch.object(subprocess, 'run') as clean:
            e.install_packages(self.packages)
            clean.assert_not_called()

    def test_metadata_refresh_ok(self):
        with patch.object(e, 'dnf_install', side_effect=[{self.bad.name}, None]) as run, \
             patch.object(subprocess, 'run', return_value=Mock(returncode=0)):
            e.install_packages(self.packages)
            self.assertEqual(run.call_count, 2)

    def test_dependency(self):
        def simulate(packages, **kwargs):
            return set() if self.bad in packages else None
        with patch.object(e, 'dnf_install', side_effect=simulate), \
             patch.object(subprocess, 'run', return_value=Mock(returncode=0)):
            failed = set()
            with self.assertRaises(RuntimeError):
                e.install_packages(self.packages, failed)
            self.assertEqual(failed, {self.bad.name})

    def test_unrelated_error(self):
        with patch.object(subprocess, 'Popen', return_value=self.process(1, 'No space left')), \
             patch.object(subprocess, 'run') as clean:
            with self.assertRaises(subprocess.CalledProcessError):
                e.install_packages(self.packages)
            clean.assert_not_called()

    def test_report_and_readiness(self):
        needs = [e.Requirement(p.name) for p in self.packages]
        rows = '\n'.join('DNO|' + '|'.join(vars(p).values()) for p in self.packages)
        output = io.StringIO()
        with patch.object(e.printers, 'checked',return_value='x86_64'), \
             patch.object(e.printers, 'command',return_value=Mock(stdout=rows, returncode=0)), \
             patch.object(e, 'system_packages', side_effect=[{}, {p.name:[p] for p in self.good}]), \
             patch.object(e, 'dnf_install', side_effect=[{self.bad.name}, {self.bad.name}, None]), \
             patch.object(subprocess, 'run',return_value=Mock(returncode=0)), redirect_stdout(output):
            self.assertEqual(e._run(needs,'koge', True, lambda a,b:0), 2)
        self.assertIn(e.SOFTWARE_PENDING + e.PROFILES['koge'] + ' — pycharm-community', output.getvalue())
        satisfied = {n.name for n in e.requirements('all')} - {self.bad.name}
        for key in ('koge','kege'):
            self.assertFalse(diag.installed_software(key,satisfied)[0])
        checks=diag.exam_results(satisfied,(True,''),(True,''),{})
        for name in ('КОГЭ','КЕГЭ'):
            self.assertFalse(checks[name].equipment[0])

    def test_plan(self):
        output = io.StringIO()
        with patch.object(gui.recovery,'track',side_effect=lambda *a:nullcontext({'status':'started'})), \
             patch.object(e,'run',side_effect=[2,2]) as run, redirect_stdout(output):
            code=gui.run_preparation(dict(steps=['software-gia9','software-gia11','network-disable'],
                                          system_backup=False, defer_network=True))
        self.assertEqual(code,2)
        self.assertIn(gui.SOFTWARE_REPORT,output.getvalue())
        self.assertIs(run.call_args_list[0].kwargs['failures'],run.call_args_list[1].kwargs['failures'])


    def test_retry_before_network(self):
        import json
        import tkinter
        from threading import Lock
        from types import SimpleNamespace
        captured = []
        class Stop(Exception):
            pass
        def factory(**kwargs):
            captured.append(sys._getframe(1).f_locals['App'])
            raise Stop
        requests = []
        def stream(action, payload, receive, started):
            requests.append(json.loads(payload))
            if len(requests) == 1:
                receive(e.REPO_ERROR + 'pycharm-community')
                receive(e.SOFTWARE_PENDING + 'PyCharm')
                receive(gui.SOFTWARE_REPORT + '[{"software-gia9": 2}, 0]')
                return 2
            receive(gui.SOFTWARE_REPORT + '[{"software-gia9": 0}, 0]')
            return 0
        with patch.object(tkinter, 'Tk', factory), self.assertRaises(Stop):
            gui.gui('Examen', SimpleNamespace(stream=stream))
        App = captured[0]
        app = App.__new__(App)
        app.busy = app.testing_environments = app.waiting_for_internet = app.stop_requested = False
        app.pending_network = app.peripherals_dialog = None
        app.host_flags = {}
        app.repo_issues = {}
        app.preparation_lock = Lock()
        app.completed_percent = 80
        for key in ('finish_preparation_timer','update_preparation_timer','update_readiness_labels',
                    'finish_preparation_network','post_event','append'):
            setattr(app, key, Mock())
        app.execute = lambda title, operation, done, *a, **k: done(operation())
        def retry(warnings, failed):
            self.assertTrue(app.repo_issues)
            self.assertIn(e.SOFTWARE_PENDING + 'PyCharm', warnings)
            self.assertEqual(failed, ['software-gia9'])
            return True
        app.retry_software_dialog = retry
        steps = ['system-update','software-gia9','shortcuts-ides','network-disable']
        app.prepare(profile=SimpleNamespace(actions=steps,answers={'confirm':True,'system_backup':False},
                                             crypto_installer_url=None, packages={}))
        self.assertEqual(requests[1]['steps'], ['software-gia9','shortcuts-ides'])
        self.assertFalse(requests[1]['system_backup'])
        self.assertEqual(app.pending_network[1:3], (0,80))
        app.finish_preparation_network.assert_called_once()
        self.assertFalse(app.repo_issues)

if __name__ == '__main__':
    unittest.main()

