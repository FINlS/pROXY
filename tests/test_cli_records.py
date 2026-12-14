import io
import json
import logging
import os
import stat
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import run
from proxy.cache import ResponseCache
from proxy.records import TrafficSummary, open_journal, record


def traffic(**fields):
    return {'kind': 'traffic', 'upload': 2, 'download': 5,
            'cache_hit': False, 'outcome': 'ok', **fields}


class TestCLI(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.start_proxy = stack.enter_context(patch('run.start_proxy', autospec=True))
        self.logging = stack.enter_context(patch('run.logging.basicConfig'))
        self.stdout = stack.enter_context(redirect_stdout(io.StringIO()))
        self.stderr = stack.enter_context(redirect_stderr(io.StringIO()))

    def test_defaults_start_proxy_without_optional_features(self):
        self.assertEqual(run.main([]), 0)

        self.start_proxy.assert_awaited_once_with(str(run.HOST), run.PORT, run.ProxyOptions())
        self.logging.assert_called_once_with(level=logging.INFO)

    def test_configured_startup_passes_options_and_closes_journals(self):
        async def check_startup(host, port, options):
            self.assertEqual((host, port), ('::1', 65535))
            self.assertEqual(options.auth.username, 'test-user')
            self.assertIsInstance(options.cache, ResponseCache)
            self.assertFalse(options.dump.closed)
            self.assertFalse(options.audit.closed)

        self.start_proxy.side_effect = check_startup
        with TemporaryDirectory() as directory, patch.dict(os.environ, PROXY_CREDENTIALS='test-user:test-password'):
            dump = str(Path(directory) / 'dump.jsonl')
            audit = str(Path(directory) / 'audit.jsonl')
            self.assertEqual(run.main(['--host', '0:0:0:0:0:0:0:1', '--port', '65535',
                                       '--debug', '--cache', '--auth', '--dump', dump, '--audit', audit]), 0)

        self.start_proxy.assert_awaited_once()
        options = self.start_proxy.await_args.args[2]
        self.assertTrue(options.dump.closed)
        self.assertTrue(options.audit.closed)
        self.logging.assert_called_once_with(level=logging.DEBUG)

    def test_invalid_arguments_exit_before_startup(self):
        cases = [
            (['--host', 'localhost'], 'argument --host:'),
            (['--port', 'abc'], 'expected an integer port'),
            (['--port', '0'], 'port must be between 1 and 65535'),
            (['--port', '65536'], 'port must be between 1 and 65535'),
            (['--audit', 'audit.jsonl'], '--audit requires --auth'),
        ]
        for option in (['--host', '127.0.0.1'], ['--port', '1234'], ['--cache'],
                       ['--dump', 'dump.jsonl'], ['--auth'], ['--audit', 'audit.jsonl']):
            cases.append((['--batch', '-', *option], '--batch cannot be combined with server options'))
        for args, message in cases:
            with self.subTest(args=args), redirect_stderr(io.StringIO()) as stderr:
                with self.assertRaises(SystemExit) as result:
                    run.main(args)
                self.assertEqual(result.exception.code, 2)
                self.assertIn(message, stderr.getvalue())
        self.start_proxy.assert_not_called()

    def test_auth_configuration_error_does_not_echo_credentials(self):
        with patch.dict(os.environ, PROXY_CREDENTIALS='invalid-secret'), patch('run.open_journal') as journal:
            self.assertEqual(run.main(['--auth', '--audit', 'audit.jsonl']), 1)

        self.assertIn('Set PROXY_CREDENTIALS to user:password', self.stderr.getvalue())
        self.assertNotIn('invalid-secret', self.stderr.getvalue())
        journal.assert_not_called()
        self.start_proxy.assert_not_called()

    def test_dump_and_audit_cannot_share_an_inode(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, PROXY_CREDENTIALS='user:password'):
            dump = Path(directory) / 'dump.jsonl'
            audit = Path(directory) / 'audit.jsonl'
            with open_journal(dump):
                pass
            os.link(dump, audit)
            self.assertEqual(run.main(['--auth', '--dump', str(dump), '--audit', str(audit)]), 1)

        self.assertIn('--dump and --audit require separate files', self.stderr.getvalue())
        self.start_proxy.assert_not_called()

    def test_runtime_error_is_reported_unless_debug_is_enabled(self):
        self.start_proxy.side_effect = OSError('cannot bind')
        self.assertEqual(run.main([]), 1)
        self.assertEqual(self.stderr.getvalue(), 'Error: cannot bind\n')

        with self.assertRaisesRegex(OSError, 'cannot bind'):
            run.main(['--debug'])

    def test_keyboard_interrupt_returns_130_and_closes_dump(self):
        self.start_proxy.side_effect = KeyboardInterrupt
        with TemporaryDirectory() as directory:
            self.assertEqual(run.main(['--dump', str(Path(directory) / 'dump.jsonl')]), 130)

        self.assertTrue(self.start_proxy.await_args.args[2].dump.closed)
        self.assertEqual(self.stderr.getvalue(), '')

    def test_batch_combines_file_and_stdin_without_starting_server(self):
        stdin = io.StringIO(json.dumps(traffic(upload=0, download=0, cache_hit=True)) + '\n')
        with TemporaryDirectory() as directory, patch('run.sys.stdin', stdin):
            dump = Path(directory) / 'dump.jsonl'
            dump.write_text(json.dumps(traffic(outcome='denied')) + '\n', encoding='utf-8')
            self.assertEqual(run.main(['--batch', str(dump), '-']), 0)

        self.assertEqual(json.loads(self.stdout.getvalue()),
                         dict(requests=2, upload=2, download=5, cache_hits=1,
                              outcomes={'denied': 1, 'ok': 1}))
        self.assertEqual(self.stderr.getvalue(), '')
        self.start_proxy.assert_not_called()

    def test_batch_errors_do_not_emit_a_partial_summary(self):
        invalid_input = json.dumps(traffic()) + '\n\ninvalid\n'
        cases = [(['-', '-'], 'standard input (-) can only be specified once'),
                 (['-'], '<stdin>:3: invalid traffic record')]
        for paths, message in cases:
            with self.subTest(paths=paths), patch('run.sys.stdin', io.StringIO(invalid_input)), \
                    redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(run.main(['--batch', *paths]), 1)
                self.assertEqual(stderr.getvalue(), f'Error: {message}\n')
        self.assertEqual(self.stdout.getvalue(), '')
        self.start_proxy.assert_not_called()


class TestJournals(unittest.TestCase):
    def test_journal_is_private_line_buffered_and_appends_json_lines(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'journal.jsonl'
            with open_journal(path) as journal:
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                record(journal, 'login', username='test-user')
                self.assertTrue(path.read_text(encoding='utf-8').endswith('\n'))
            with open_journal(path) as journal:
                record(journal, 'traffic', outcome='ok')
            text = path.read_text(encoding='utf-8')

        self.assertTrue(text.endswith('\n'))
        first, second = map(json.loads, text.splitlines())
        for event in (first, second):
            self.assertEqual(datetime.fromisoformat(event.pop('time')).utcoffset(), timedelta(0))
        self.assertEqual(first, {'kind': 'login', 'username': 'test-user'})
        self.assertEqual(second, {'kind': 'traffic', 'outcome': 'ok'})

    def test_existing_journal_with_group_or_other_permissions_is_rejected(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'journal.jsonl'
            path.write_text('existing\n', encoding='utf-8')
            for mode in (0o640, 0o602):
                with self.subTest(mode=oct(mode)):
                    path.chmod(mode)
                    with self.assertRaisesRegex(ValueError, 'private permissions'), open_journal(path):
                        pass
                    self.assertEqual(path.read_text(encoding='utf-8'), 'existing\n')

    @unittest.skipUnless(hasattr(os, 'O_NOFOLLOW'), 'requires O_NOFOLLOW')
    def test_symlink_to_private_journal_is_rejected(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / 'target.jsonl'
            link = Path(directory) / 'journal.jsonl'
            with open_journal(target):
                pass
            link.symlink_to(target)
            with self.assertRaises(OSError), open_journal(link):
                pass


class TestTrafficSummary(unittest.TestCase):
    def test_empty_then_incremental_aggregation_ignores_blank_lines(self):
        summary = TrafficSummary()
        self.assertEqual(summary.result(), dict(requests=0, upload=0, download=0, cache_hits=0, outcomes={}))

        summary.add(['\n', json.dumps(traffic()), '  \n'], 'first.jsonl')
        summary.add([json.dumps(traffic(cache_hit=True)),
                     json.dumps(traffic(upload=0, download=0, outcome='denied'))], 'second.jsonl')

        self.assertEqual(summary.result(), dict(requests=3, upload=4, download=10, cache_hits=1,
                                                outcomes={'ok': 2, 'denied': 1}))

    def test_invalid_records_report_source_line_without_counting_bad_row(self):
        invalid = ['{', 'null', '{}']
        invalid.extend(json.dumps(traffic(**changes)) for changes in (
            {'kind': 'login'}, {'upload': -1}, {'upload': True}, {'download': 1.5},
            {'download': '5'}, {'cache_hit': 1}, {'outcome': None},
        ))
        for line in invalid:
            with self.subTest(line=line):
                summary = TrafficSummary()
                with self.assertRaisesRegex(ValueError, r'^traffic\.jsonl:3: invalid traffic record$'):
                    summary.add(['\n', json.dumps(traffic()), line], 'traffic.jsonl')
                self.assertEqual(summary.result(), dict(requests=1, upload=2, download=5, cache_hits=0,
                                                        outcomes={'ok': 1}))
