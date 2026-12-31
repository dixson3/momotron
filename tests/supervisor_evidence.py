"""Validate public qualification records. Never copy source receipts to the export."""
import json
import math
from pathlib import Path

ROOT = Path(__file__).parent / 'fixtures' / 'supervisor'
CONTRACT = json.loads((ROOT / 'contract.json').read_text())['qualification']
EXPECTED = json.loads((ROOT / 'public-cases.json').read_text())


def required(condition, field):
    if not condition:
        raise ValueError('invalid qualification field ' + field)


def project_record(raw, case):
    expected = EXPECTED['cases'][case]
    clean = {}
    counts = dict(prompts=1, controllers=expected['launches'], unaccounted_children=0,
                  duplicate_writers=0, unsafe_acceptances=0, missing_decisions=0)
    if 'fault' in expected:
        counts.update(acceptances=0, guarded_closes=0, acknowledgments=0)
    else:
        counts.update(acceptances=1, guarded_closes=1, effects=1)
    for key, goal in counts.items():
        required(type(raw[key]) is int and raw[key] == goal, key)
        clean[key] = goal
    required(raw['reason'] == expected['reason'], 'reason')
    clean['reason'] = expected['reason']
    for key in (() if 'fault' in expected else ('accepted_digest', 'pending_digest', 'receipt_digest')):
        value = raw[key]
        required(isinstance(value, str) and len(value) == 64 and all(c in '0123456789abcdef' for c in value), key)
        clean[key] = value
    if 'fault' not in expected:
        required(len({clean[key] for key in ('accepted_digest', 'pending_digest', 'receipt_digest')}) == 1, 'digest')
    for key in ('inspect', 'shutdown', 'other_progress', 'outer'):
        value = raw[key]
        required(type(value) in (int, float) and math.isfinite(value) and 0 <= value <= CONTRACT[key], key)
        clean[key] = value
    required(raw['ordered'] is True, 'order')
    clean['ordered'] = True
    if 'fault' not in expected:
        required(raw['replayed'] is True, 'replay')
        clean['replayed'] = True
    return clean


def collect(directory, *, incomplete=False):
    records = {}
    missing = []
    for backend in EXPECTED['stores']:
        for case, entry in EXPECTED['cases'].items():
            name = backend + '-' + case
            path = directory / (name + '.json')
            if incomplete and not path.exists():
                missing.append(name)
                continue
            required(not path.is_symlink(), 'source')
            row = json.loads(path.read_text())
            required(row['version'] == EXPECTED['version'] and row['alias'] == name, 'alias')
            required(set(row['projects']) == set(entry['projects']), 'projects')
            records[name] = {key: project_record(row['projects'][key], case) for key in entry['projects']}
    return dict(version=EXPECTED['version'], records=records, missing=missing, complete=not missing)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    report = collect(args.directory, incomplete=True)
    print(json.dumps(report, sort_keys=True, indent=2))
    if report['missing']:
        raise SystemExit(1)
