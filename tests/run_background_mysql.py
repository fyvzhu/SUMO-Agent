"""Reuse the isolated DB allocator for the focused background regression suite."""
import asyncio
import os
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from run_isolated_mysql_suite import allocate

if __name__=='__main__':
    url,name=asyncio.run(allocate());os.environ['TEST_DATABASE_URL']=url
    print('Dedicated background test database: '+name,flush=True)
    suite=unittest.defaultTestLoader.loadTestsFromName('test_background_resilience')
    result=unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(not result.wasSuccessful())
