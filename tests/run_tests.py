"""Run offline checks and keep a local machine-readable result (never imported by production)."""
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
suite = unittest.defaultTestLoader.discover(str(ROOT / 'tests'), pattern='test_*.py')
stream = io.StringIO()
result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
report = {
    'tests': result.testsRun,
    'passed': result.testsRun - len(result.skipped) - len(result.failures) - len(result.errors),
    'failures': len(result.failures),
    'errors': len(result.errors), 'skipped': len(result.skipped),
    'successful': result.wasSuccessful(), 'details': stream.getvalue(),
}
(ROOT / 'tests' / 'last_result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps({key: value for key, value in report.items() if key != 'details'}))
sys.exit(not result.wasSuccessful())
