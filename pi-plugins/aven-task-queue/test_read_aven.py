import json
import unittest
from unittest.mock import patch

from read_aven import snapshot


class AvenSnapshotTest(unittest.TestCase):
    def test_unions_views_and_uses_aven_flags(self):
        ready = {'id': '1', 'ref': 'P-1', 'title': 'Ready', 'project': 'p', 'private': 'omitted'}
        blocked = {'id': '2', 'ref': 'P-2', 'title': 'Blocked', 'blocked_by': 2}
        upcoming = {'id': '3', 'ref': 'P-3', 'title': 'Upcoming'}
        epic = {'id': '4', 'ref': 'P-4', 'title': 'Epic', 'is_epic': True}
        fixtures = {
            ('list', '-A'): [ready, blocked, {'id': '5', 'deleted': True}],
            ('list', '-A', '--ready'): [ready],
            ('list', '-A', '--blocked'): [blocked],
            ('list', '-A', '--upcoming'): [upcoming],
            ('list', '-A', '--epics'): [epic],
            ('project', 'list'): [{'key': 'p', 'name': 'Project'}],
        }

        def read(cmd, timeout):
            self.assertEqual(cmd[0], '/cli/aven')
            self.assertEqual(cmd[-3:], ['--workspace', 'sample', '--json'])
            self.assertGreater(timeout, 0)
            return json.dumps(fixtures[tuple(cmd[1:-3])]).encode()

        with patch('read_aven.subprocess.check_output', side_effect=read) as cli:
            data = snapshot('/cli/aven', 'sample')
        self.assertEqual(cli.call_count, len(fixtures))
        self.assertEqual(data['projects'], {'p': 'Project'})
        tasks = {t['ref']: t for t in data['tasks']}
        self.assertEqual(set(tasks), {'P-1', 'P-2', 'P-3', 'P-4'})
        self.assertNotIn('private', tasks['P-1'])
        self.assertTrue(tasks['P-1']['ready'])
        self.assertFalse(tasks['P-2']['ready'])
        self.assertTrue(tasks['P-2']['blocked'])
        self.assertEqual(tasks['P-2']['blocked_by'], 2)
        self.assertTrue(tasks['P-3']['upcoming'])
        self.assertTrue(tasks['P-4']['is_epic'])

    def test_invalid_cli_response_is_not_a_snapshot(self):
        with patch('read_aven.subprocess.check_output', return_value=b'{}'):
            with self.assertRaises(ValueError):
                snapshot('aven', 'default')
