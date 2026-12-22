"""Create a new uniquely named dedicated test DB; never clean the business DB."""
import asyncio
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'tests'))
os.environ['LOG_DIR']=str(ROOT/'tests/results/mysql-suite-logs'/uuid4().hex)
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from backend.config.config import settings


async def allocate():
    url=make_url(settings.database_url)
    name='sumo_agent_test_network_v2_'+uuid4().hex[:12]
    assert re.fullmatch(r'sumo_agent_test_[a-z0-9_]+',name)
    # The application's account intentionally cannot create databases. Use the
    # already configured local container admin only for this new isolated DB;
    # never change the app account's grants or emit its credentials.
    secret=subprocess.check_output(['docker','exec','sumo-agent-mysql','printenv','MYSQL_ROOT_PASSWORD'],text=True).strip()
    url=url.set(username='root',password=secret)
    engine=create_async_engine(url.set(database=None))
    try:
        async with engine.begin() as connection:
            await connection.execute(text(f'CREATE DATABASE `{name}` CHARACTER SET utf8mb4'))
    finally:
        await engine.dispose()
    return url.set(database=name).render_as_string(hide_password=False),name


if __name__=='__main__':
    url,name=asyncio.run(allocate())
    os.environ['TEST_DATABASE_URL']=url
    print('Dedicated database allocated: '+name,flush=True)
    suite = (unittest.defaultTestLoader.loadTestsFromNames(sys.argv[1:]) if sys.argv[1:]
             else unittest.defaultTestLoader.discover(str(ROOT / 'tests'), pattern='test_*.py'))
    result=unittest.TextTestRunner(verbosity=2).run(suite)
    report={'database':name,'tests':result.testsRun,'passed':result.testsRun-len(result.failures)-len(result.errors)-len(result.skipped),
            'failures':len(result.failures),'errors':len(result.errors),'skipped':len(result.skipped),'successful':result.wasSuccessful()}
    latest = ROOT/'tests/results/latest'
    latest.mkdir(parents=True, exist_ok=True)
    if not sys.argv[1:]:
        (latest/'network_v2_mysql_result.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report),flush=True)
    raise SystemExit(not result.wasSuccessful())
