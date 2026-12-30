"""Read-only Aven CLI adapter for the Pi Roam task queue widget."""

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone


FIELDS = (
    'ref', 'title', 'project', 'priority', 'status', 'is_epic', 'blocked_by',
    'available_at', 'due_on', 'labels',
)


def snapshot(aven, workspace):
    def read(*args):
        raw = subprocess.check_output(
            [aven, *args, '--workspace', workspace, '--json'], timeout=15,
        )
        records = json.loads(raw)
        if not isinstance(records, list) or any(not isinstance(t, dict) for t in records):
            raise ValueError('Expected an Aven JSON list of objects')
        return records

    base = read('list', '-A')
    views = {
        flag: read('list', '-A', '--' + flag)
        for flag in ('ready', 'blocked', 'upcoming', 'epics')
    }
    projects = read('project', 'list')
    # Union the views to include tasks omitted by the default availability filter.
    # Keep the first row per ID; use the dedicated CLI views for readiness flags.
    records = {}
    for group in (base, *views.values()):
        for row in group:
            if not row.get('deleted'):
                records.setdefault(row['id'], row)
    membership = {flag: {t['id'] for t in rows} for flag, rows in views.items()}
    tasks = [
        {
            **{f: t.get(f) for f in FIELDS},
            'ready': key in membership['ready'] and key not in membership['blocked'],
            'blocked': key in membership['blocked'],
            'upcoming': key in membership['upcoming'],
        }
        for key, t in records.items()
    ]
    return {
        'workspace': workspace,
        'refreshed': datetime.now(timezone.utc).isoformat(),
        'projects': {p['key']: p['name'] for p in projects},
        'tasks': tasks,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--aven', default='aven', help='Aven executable (default: aven on PATH)')
    parser.add_argument('--workspace', default='default', help='Aven workspace name or key')
    args = parser.parse_args()
    try:
        data = snapshot(args.aven, args.workspace)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        print(f'Aven refresh failed: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(data))
    return 0


if __name__ == '__main__':
    sys.exit(main())
