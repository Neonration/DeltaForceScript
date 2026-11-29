"""Launcher tests use temporary files and mocked children; never install or open GUI."""
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import launcher


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = self.root / 'app'
        self.payload = self.root / 'payload'
        self.app.mkdir()
        self.payload.mkdir()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(launcher, 'app_dir', return_value=self.app))
        self.stack.enter_context(patch.object(launcher, 'payload_dir', return_value=self.payload))
        self.stack.enter_context(redirect_stdout(io.StringIO()))

    def make_payload(self):
        source = self.payload / 'app'
        source.mkdir()
        for name in launcher.SOURCE_FILES:
            (source / name).write_text('new source', encoding='utf-8')
        (source / 'regions_2k.json').write_text(json.dumps({'buy': [1, 2], 'new': [3, 4]}))

    def make_runtime_payload(self):
        with zipfile.ZipFile(self.payload / launcher.PY_ZIP, 'w') as archive:
            for name in ('python.exe', 'python311.dll', 'python311.zip'):
                archive.writestr(name, b'original-' + name.encode())
            archive.writestr(launcher.PTH_NAME, b'#import site')
        pip = self.payload / 'bootstrap' / 'pip'
        pip.mkdir(parents=True)
        (pip / '__main__.py').write_text('# bootstrap')

    def test_upgrade_preserves_user_calibration_and_settings(self):
        self.make_payload()
        (self.app / 'main_gui.py').write_text('old source')
        (self.app / 'regions_2k.json').write_text('{"buy": [9, 8], "custom": [7]}', encoding='utf-8-sig')
        settings = self.app / 'user_config.json'
        settings.write_text('{"private": true}')
        launcher.copy_sources()
        self.assertEqual((self.app / 'main_gui.py').read_text(), 'new source')
        self.assertEqual(json.loads((self.app / 'regions_2k.json').read_text()),
                         {'buy': [9, 8], 'new': [3, 4], 'custom': [7]})
        self.assertEqual(settings.read_text(), '{"private": true}')

    def test_invalid_user_json_and_interrupted_write_preserve_existing_file(self):
        self.make_payload()
        target = self.app / 'regions_2k.json'
        target.write_bytes(b'{invalid')
        launcher.copy_sources()
        self.assertEqual(target.read_bytes(), b'{invalid')
        with patch.object(Path, 'replace', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                launcher.replace_bytes(target, b'new')
        self.assertEqual(target.read_bytes(), b'{invalid')
        self.assertFalse(target.with_name(target.name + '.tmp').exists())

    def test_incomplete_source_payload_fails_before_overwriting_any_source(self):
        self.make_payload()
        (self.payload / 'app' / 'README.md').unlink()
        old = self.app / 'main_gui.py'
        old.write_text('old source')
        with self.assertRaisesRegex(RuntimeError, 'README.md'):
            launcher.copy_sources()
        self.assertEqual(old.read_text(), 'old source')

    def test_partial_and_corrupt_runtime_repairs_core_and_preserves_packages(self):
        self.make_runtime_payload()
        runtime = self.app / 'runtime' / 'python'
        runtime.mkdir(parents=True)
        (runtime / 'python.exe').write_bytes(b'original-python.exe')
        (runtime / 'python311.dll').write_bytes(b'corrupt--python311.dll')
        user_package = runtime / 'Lib' / 'site-packages' / 'preserved.py'
        user_package.parent.mkdir(parents=True)
        user_package.write_text('keep')
        with patch.object(launcher, 'run_py', return_value=(0, 'pip ok')):
            result = launcher.ensure_runtime()
        self.assertEqual(result, runtime / 'python.exe')
        self.assertEqual((runtime / 'python311.dll').read_bytes(), b'original-python311.dll')
        self.assertTrue((runtime / 'python311.zip').is_file())
        self.assertTrue((user_package.parent / 'pip' / '__main__.py').is_file())
        self.assertEqual(user_package.read_text(), 'keep')
        self.assertIn('..\\..\nimport site', (runtime / launcher.PTH_NAME).read_text())

    def test_broken_existing_pip_is_replaced_and_rechecked(self):
        self.make_runtime_payload()
        pip = self.app / 'runtime' / 'python' / 'Lib' / 'site-packages' / 'pip'
        pip.mkdir(parents=True)
        (pip / '__main__.py').write_text('broken')
        with patch.object(launcher, 'run_py', side_effect=[(1, 'broken'), (0, 'fixed')]) as run:
            launcher.ensure_runtime()
        self.assertEqual(run.call_count, 2)
        self.assertEqual((pip / '__main__.py').read_text(), '# bootstrap')

    def run_main(self, *args, healthy=(True,), install_ok=True):
        with ExitStack() as stack:
            p = stack.enter_context
            p(patch.object(sys, 'argv', ['DeltaForceScript.exe', *args]))
            p(patch.object(launcher, 'setup_console'))
            p(patch.object(launcher, 'is_frozen', return_value=True))
            uac = p(patch.object(launcher, 'relaunch_as_admin'))
            p(patch.object(launcher, 'is_admin', return_value=False))
            copy = p(patch.object(launcher, 'copy_sources'))
            runtime = p(patch.object(launcher, 'ensure_runtime', return_value=self.app / 'python.exe'))
            check = p(patch.object(launcher, 'check_environment', side_effect=healthy))
            install = p(patch.object(launcher, 'install_deps', return_value=install_ok))
            gui = p(patch.object(launcher, 'start_child'))
            prompt = p(patch('builtins.input', side_effect=AssertionError('interactive prompt')))
            result = launcher.main()
        return result, SimpleNamespace(uac=uac, copy=copy, runtime=runtime,
                                       check=check, install=install, gui=gui, prompt=prompt)

    def test_check_is_read_only_noninteractive_and_propagates_failures(self):
        for healthy in (True, False):
            with self.subTest(healthy=healthy):
                result, mocked = self.run_main('--check', healthy=(healthy,))
                self.assertEqual(result, 0 if healthy else 1)
                for action in (mocked.uac, mocked.copy, mocked.runtime, mocked.install, mocked.gui, mocked.prompt):
                    action.assert_not_called()

    def test_install_only_verifies_installation_without_uac_gui_or_prompt(self):
        for installed, verified in ((True, True), (True, False), (False, False)):
            with self.subTest(installed=installed, verified=verified):
                result, mocked = self.run_main('--install-only', healthy=(False, verified), install_ok=installed)
                self.assertEqual(result, 0 if installed and verified else 1)
                mocked.copy.assert_called_once()
                mocked.runtime.assert_called_once()
                mocked.install.assert_called_once()
                self.assertEqual(mocked.check.call_count, 2 if installed else 1)
                mocked.uac.assert_not_called()
                mocked.gui.assert_not_called()
                mocked.prompt.assert_not_called()

    def test_missing_runtime_or_failed_child_check_is_unhealthy(self):
        py = self.app / 'python.exe'
        with patch.object(launcher, 'run_py') as run:
            self.assertFalse(launcher.check_environment(py))
            run.assert_not_called()
        py.touch()
        with patch.object(launcher, 'run_py', side_effect=OSError('bad executable')):
            self.assertFalse(launcher.check_environment(py))
        with patch.object(launcher, 'run_py', side_effect=[(0, ''), (1, 'bad Paddle')]):
            self.assertFalse(launcher.check_environment(py))

    def test_dependency_probe_rejects_old_version_and_import_failure(self):
        for version, import_error in (('1.0', None), ('2.0', ImportError('missing DLL'))):
            with self.subTest(version=version, import_error=import_error), \
                    patch.object(Path, 'read_text', return_value='example==2.0'), \
                    patch('importlib.metadata.version', return_value=version), \
                    patch('importlib.import_module', side_effect=import_error):
                with self.assertRaises(SystemExit) as stopped:
                    exec(launcher.CHECK_CODE, {})
                self.assertEqual(stopped.exception.code, 1)

    def test_valid_cpu_paddle_is_kept_during_other_dependency_upgrade(self):
        with patch.object(launcher, 'run_py', return_value=(0, 'healthy CPU')) as run, \
                patch.object(launcher, 'pip_install', return_value=0) as install:
            self.assertTrue(launcher.install_deps(self.app / 'python.exe', None))
        self.assertEqual(install.call_count, 1)  # Only requirement.txt, no Paddle replacement.
        self.assertFalse(any('uninstall' in args.args[1] for args in run.call_args_list))

    def test_gpu_failure_removes_gpu_before_cpu_fallback(self):
        events = []

        def run(py, args, tee=None):
            events.append(('run', args))
            return (1, 'missing') if args == ['-c', launcher.PADDLE_CHECK_CODE] else (0, '')

        def install(py, args, tee):
            events.append(('install', args))
            return 1 if args[0] == 'paddlepaddle-gpu==3.4.0' else 0

        with patch.object(launcher, 'run_py', side_effect=run), \
                patch.object(launcher, 'pip_install', side_effect=install):
            self.assertTrue(launcher.install_deps(self.app / 'python.exe', None))
        cpu_index = next(i for i, event in enumerate(events) if event[0] == 'install'
                         and event[1][0] == 'paddlepaddle==3.4.0')
        self.assertEqual(events[cpu_index - 1],
                         ('run', ['-m', 'pip', 'uninstall', '-y', 'paddlepaddle-gpu']))

    def test_external_child_resets_dll_and_python_environment_then_restores(self):
        bundle = self.root / '_MEI123'
        changes = []
        set_directory = Mock(side_effect=lambda path: changes.append(path))
        kernel32 = SimpleNamespace(SetDllDirectoryW=set_directory)
        env = {'PYTHONHOME': 'wrong', 'PYTHONPATH': 'wrong',
               'PATH': os.pathsep.join([str(bundle), str(bundle / 'DLLs'), str(self.app)])}
        with patch.object(launcher, 'is_frozen', return_value=True), \
                patch.object(sys, 'platform', 'win32'), patch.object(sys, '_MEIPASS', str(bundle), create=True), \
                patch.object(launcher.ctypes, 'windll', SimpleNamespace(kernel32=kernel32), create=True), \
                patch.dict(os.environ, env, clear=True), \
                patch.object(launcher.subprocess, 'Popen', side_effect=OSError('start failed')) as popen:
            with self.assertRaises(OSError):
                launcher.start_child(['python.exe', '-V'])
        self.assertEqual(changes, [None, str(bundle)])
        child = popen.call_args.kwargs
        self.assertEqual(child['cwd'], str(self.app))
        self.assertEqual(child['env']['PATH'], str(self.app))
        self.assertNotIn('PYTHONHOME', child['env'])
        self.assertNotIn('PYTHONPATH', child['env'])

    def test_uac_relaunch_gets_independent_pyinstaller_extraction(self):
        observed = []
        shell = SimpleNamespace(ShellExecuteW=Mock(side_effect=lambda *args:
                                                  observed.append(os.environ.get('PYINSTALLER_RESET_ENVIRONMENT')) or 33))
        with patch.object(launcher.ctypes, 'windll', SimpleNamespace(shell32=shell), create=True), \
                patch.dict(os.environ, {'PYINSTALLER_RESET_ENVIRONMENT': 'previous'}):
            self.assertTrue(launcher.relaunch_as_admin())
            self.assertEqual(os.environ['PYINSTALLER_RESET_ENVIRONMENT'], 'previous')
        self.assertEqual(observed, ['1'])


if __name__ == '__main__':
    unittest.main()
