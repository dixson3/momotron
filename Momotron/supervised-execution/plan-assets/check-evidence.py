"""Validate review/trial evidence shape; this is not a substitute for independent review."""
import json
import sys
from pathlib import Path

mode, filename = sys.argv[1:]
path = Path(filename)
try:
    doc = json.loads(path.read_text())
except (OSError, ValueError) as exc:
    raise SystemExit(f'Cannot read evidence: {exc}') from exc
if not isinstance(doc, dict):
    raise SystemExit('Evidence must be an object')

def require(condition, message):
    if not condition:
        raise SystemExit(message)

require(doc.get('schema') == 'supervised-execution-evidence/1', 'wrong evidence schema')
require(isinstance(doc.get('summary'), str) and doc['summary'].strip(), 'missing summary')
require(isinstance(doc.get('checks'), list) and doc['checks'], 'missing executed checks')
for check in doc['checks']:
    require(isinstance(check, dict), 'invalid check')
    require(isinstance(check.get('argv'), list) and check['argv'], 'missing check argv')
    require(isinstance(check.get('exit_code'), int), 'missing actual exit code')
    require(check.get('log'), 'missing log reference')
    log = (path.parent / check['log']).resolve()
    require(log.is_relative_to(path.parent.resolve()) and log.is_file(), 'missing/local-only log required')
if mode == 'review':
    require(doc.get('verdict') == 'PASS', 'independent review did not pass')
    require(all(c['exit_code'] == 0 for c in doc['checks']), 'a review check failed')
    require(isinstance(doc.get('findings'), list), 'missing findings list')
    require(all(isinstance(f, dict) and f.get('severity') in ('low', 'info') for f in doc['findings']),
            'unresolved medium/high findings or malformed findings')
    require(doc.get('independent_session') is True, 'review was not independent')
elif mode == 'trial':
    require(doc.get('verdict') in ('PASS', 'FAIL', 'INCONCLUSIVE'), 'missing honest trial verdict')
    require(doc.get('authorization_evidence'), 'missing live-trial authorization reference')
    require(isinstance(doc.get('prompt_count'), int) and 0 <= doc['prompt_count'] <= 24, 'prompt budget exceeded')
    require(isinstance(doc.get('elapsed_seconds'), (int, float)) and 0 <= doc['elapsed_seconds'] <= 2700,
            'wall-clock budget exceeded')
    require(isinstance(doc.get('arms'), list), 'missing arm records')
    require(set(a.get('policy') for a in doc['arms']) ==
            {'fresh-per-attempt', 'persistent-group', 'bounded-group'}, 'missing comparison policies')
    for arm in doc['arms']:
        require(arm.get('status') in ('PASS', 'FAIL', 'INCONCLUSIVE', 'NOT_RUN'), 'invalid arm status')
        require(arm.get('reason'), 'each arm needs an evidence summary or reason not run')
    if doc['verdict'] == 'PASS':
        require(all(a['status'] == 'PASS' for a in doc['arms']), 'PASS requires all arms passing')
        require(all(c['exit_code'] == 0 for c in doc['checks']), 'PASS with failed checks')
else:
    raise SystemExit('unknown evidence mode')
print('Evidence structure valid; interpretation remains subject to human review.')
