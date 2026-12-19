"""Exercise the real Loguru configuration in a separate process."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class LogContextTests(unittest.TestCase):
    def test_context_isolation_standard_logging_bridge_and_redaction(self):
        script = r'''
import asyncio, json, logging
from backend.infrastructure.logging import configure_logging, logger
configure_logging()
records=[]
logger.add(lambda message: records.append({'text':message.record['message'], **message.record['extra']}))
async def task(label):
    with logger.contextualize(request_id='req-'+label,job_id='job-'+label):
        await asyncio.sleep(0)
        logging.getLogger('third.party').warning('api_key=secret-'+label)
        logger.info('phase {} password=hidden',label)
async def main(): await asyncio.gather(task('a'),task('b'))
asyncio.run(main())
print(json.dumps(records))
'''
        result = subprocess.run([sys.executable, '-c', script], cwd=ROOT,
            text=True, encoding='utf-8', capture_output=True, timeout=20)
        self.assertEqual(0, result.returncode, result.stderr)
        records = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual(4, len(records))
        for record in records:
            self.assertEqual(record['request_id'].replace('req-', ''), record['job_id'].replace('job-', ''))
            self.assertNotIn('secret-', record['text'])
            self.assertNotIn('hidden', record['text'])
        self.assertIn('job=job-a', result.stdout)
        self.assertNotIn('request=req-a', result.stdout)
        self.assertNotIn('secret-a', result.stdout)


if __name__ == '__main__': unittest.main()
