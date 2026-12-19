"""Reuse the existing real dialogue runner with an isolated DB and stable services."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from run_isolated_mysql_suite import allocate


def ready(url, process):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError('Isolated service exited before readiness; inspect service log')
        try:
            response = httpx.get(url, timeout=3)
            if response.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(.5)
    raise TimeoutError('Isolated service did not become ready')


def stop(process):
    if process and process.poll() is None:
        if sys.platform == 'win32':
            # Only trees started by this runner; never stop the user's servers.
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                           capture_output=True, timeout=15)
        else:
            process.terminate()
        process.wait(timeout=15)


def main():
    (ROOT/'tests/results/live').mkdir(parents=True,exist_ok=True)
    url, name = asyncio.run(allocate())
    environment = os.environ.copy()
    environment['DATABASE_URL'] = url
    environment['SUMO_TEST_BASE_URL'] = 'http://127.0.0.1:5175'
    environment['SUMO_TEST_REPORT'] = str(ROOT/'tests/results/live/network_v2_live_places_isolated.json')
    environment['OUTPUT_ROOT'] = str(ROOT/'outputs/diagnostics'/name)
    environment['UPLOAD_ROOT'] = str(ROOT/'workspace/diagnostics'/name/'uploads')
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
    backend = frontend = None
    with (ROOT/'tests/results/live/places_isolated_backend.log').open('w', encoding='utf-8') as backend_log, \
         (ROOT/'tests/results/live/places_isolated_vite.log').open('w', encoding='utf-8') as frontend_log:
        try:
            backend = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'backend.api.app:app',
                '--host', '127.0.0.1', '--port', '8101'], cwd=ROOT, env=environment,
                stdout=backend_log, stderr=subprocess.STDOUT, creationflags=flags)
            ready('http://127.0.0.1:8101/health', backend)
            node = shutil.which('node')
            frontend = subprocess.Popen([node, str(ROOT/'frontend/node_modules/vite/bin/vite.js'),
                '--config', str(ROOT/'tests/vite_places_isolated.config.mjs')], cwd=ROOT,
                env=environment, stdout=frontend_log, stderr=subprocess.STDOUT, creationflags=flags)
            ready('http://127.0.0.1:5175/', frontend)
            print(json.dumps({'isolated_database': name, 'backend':8101,'frontend':5175,'reload':False}), flush=True)
            result = subprocess.run([sys.executable, str(ROOT/'tests/network_v2_live_e2e.py'),
                '--places-download'], cwd=ROOT, env=environment, creationflags=flags,
                stdout=sys.stdout, stderr=subprocess.STDOUT)
            return result.returncode
        finally:
            stop(frontend)
            stop(backend)


if __name__ == '__main__': raise SystemExit(main())
