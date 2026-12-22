"""Production must import and execute from a package that contains no tests/.

Uses installed runtime dependencies and SUMO, not an installed copy of this app.
The isolated subprocess cannot import this test module or its helpers.
"""
import ast
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

PROBE = r'''
import asyncio, importlib, importlib.abc, json, os, pkgutil, sys
from pathlib import Path
root=Path(sys.argv[1]).resolve()
assert not (root/'tests').exists()
sys.path.insert(0,str(root))
class NoTestImports(importlib.abc.MetaPathFinder):
    def find_spec(self,fullname,path=None,target=None):
        name=fullname.split('.')[0]
        if name=='tests' or name.startswith('test_'):
            raise ImportError('Production attempted a test-only import: '+fullname)
sys.meta_path.insert(0,NoTestImports())
for key,relative in [('OUTPUT_ROOT','outputs'),('UPLOAD_ROOT','uploads'),('WORKSPACE_ROOT','legacy')]:
    os.environ[key]=str(root/relative)
if os.environ.get('TEST_DATABASE_URL'):
    os.environ['DATABASE_URL']=os.environ['TEST_DATABASE_URL']
else:
    os.environ.pop('DATABASE_URL',None)
import backend
assert Path(backend.__file__).resolve().is_relative_to(root)
modules=[]
for item in pkgutil.walk_packages(backend.__path__,'backend.'):
    module=importlib.import_module(item.name)
    if getattr(module,'__file__',None):
        assert Path(module.__file__).resolve().is_relative_to(root),item.name
    modules.append(item.name)
from backend.agent.dialogue import DialogueEngine
from backend.agent.skill_discovery import skill_files
from backend.agent.contracts import tools
from backend.agent.turn import Turn
from backend.domain.state import DialogueState
from backend.domain.messages import MessageType,UserMessage
from backend.skill_runtime.loader import load_manifest
from backend.skill_runtime.runtime import SkillRuntime
from backend.config.config import settings
async def main():
    engine=DialogueEngine()
    state=DialogueState('standalone')
    state.start_session()
    state.begin_turn(UserMessage('standalone','one',MessageType.TEXT,text='real network'))
    turn=Turn(engine,state)
    assert 'inspect_file' in tools(turn) and 'submit_task' not in tools(turn)
    assert '/skills/traffic-generation-skill/SKILL.md' in skill_files()
    from backend.skill_runtime.traffic_models import TRAFFIC_SKILL
    for name in ('real-network-generation-skill','simplified-network-generation-skill','network-query-skill','network-edit-skill','network-visualization-skill',TRAFFIC_SKILL):
        assert load_manifest(settings.skill_root,name).name==name
    result=await SkillRuntime(settings.skill_root,timeout_seconds=30).invoke(
        'simplified-network-generation-skill',{'nx':3,'ny':3,'road_length_m':100,'lanes':1},root/'grid-output')
    assert result.metadata['validated'] is True
    runtime=SkillRuntime(settings.skill_root,timeout_seconds=30)
    source=result.artifacts['network']
    query=await runtime.invoke('network-query-skill',{'source_file':str(source),'operation':'summary'})
    assert query.metadata['result']['edge_count']==48
    visual=await runtime.invoke('network-visualization-skill',{'source_file':str(source)})
    assert len(visual.metadata['result']['edges'])==48
    query=await runtime.invoke('network-query-skill',{'source_file':str(source),'operation':'search_roads'})
    edge=query.metadata['result']['matches'][0]['edge_id']
    import hashlib
    demand=await runtime.invoke('traffic-generation-skill',{'method':'random','source_file':str(source),
        'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),'vehicle_count':4},root/'traffic-output')
    assert demand.metadata['validated'] and demand.metadata['arrival_process']=='conditional_poisson' and demand.metadata['vehicle_count']==4
    assert demand.metadata['validation']['expected_vehicles']==4
    assert demand.metadata['vehicle_count']==demand.metadata['validation']['load_metrics']['planned']>0
    edited=await runtime.invoke('network-edit-skill',{'source_file':str(source),
        'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),'operation':'set_speed',
        'edge_ids':[edge],'speed_kmh':30},root/'edit-output')
    assert edited.metadata['validated'] is True
    startup=False
    if os.environ.get('TEST_DATABASE_URL'):
        from backend.api.app import app,health
        async with app.router.lifespan_context(app):
            status=await health()
            assert status['database'] and status['netconvert'],status
            startup=True
    print(json.dumps({'modules_imported':len(modules),'tests_directory_present':False,
        'flow_and_skills_loaded':True,'actual_grid_generated':True,'application_lifespan_verified':startup}))
asyncio.run(main())
'''


class RuntimeIndependenceTests(unittest.TestCase):
    def test_production_imports_and_resource_paths_do_not_reference_tests(self):
        findings=[]
        for path in (ROOT/'backend').rglob('*.py'):
            source=path.read_text(encoding='utf-8-sig')
            for node in ast.walk(ast.parse(source,filename=str(path))):
                names=([alias.name for alias in node.names] if isinstance(node,ast.Import) else
                       [node.module or ''] if isinstance(node,ast.ImportFrom) else [])
                for name in names:
                    if name.split('.')[0]=='tests' or name.split('.')[0].startswith('test_'):
                        findings.append(str(path.relative_to(ROOT))+': '+name)
                if isinstance(node,ast.Constant) and isinstance(node.value,str) and re.search(r'(^|[/\\])tests[/\\]',node.value):
                    findings.append(str(path.relative_to(ROOT))+': test resource path')
        for path in (ROOT/'frontend/src').rglob('*'):
            if path.suffix in {'.js','.vue','.css'}:
                if re.search(r'''(?:from\s*|import\s*\(|require\s*\()["'][^"']*(?:/|\\)tests(?:/|\\)''',path.read_text(encoding='utf-8')):
                    findings.append(str(path.relative_to(ROOT))+': test import')
        self.assertEqual([],findings)

    def test_packaged_application_without_tests_loads_and_generates_real_grid(self):
        with tempfile.TemporaryDirectory(prefix='sumo-production-package-') as temporary:
            bundle=Path(temporary).resolve()
            shutil.copytree(ROOT/'backend',bundle/'backend',ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
            shutil.copy2(ROOT/'requirements.txt',bundle/'requirements.txt')
            self.assertFalse((bundle/'tests').exists())
            environment=os.environ.copy()
            environment.pop('PYTHONPATH',None)
            completed=subprocess.run([sys.executable,'-I','-c',PROBE,str(bundle)],cwd=bundle,env=environment,
                text=True,encoding='utf-8',errors='replace',capture_output=True,timeout=90)
            self.assertEqual(0,completed.returncode,completed.stdout+'\n'+completed.stderr)
            report=json.loads(completed.stdout.strip().splitlines()[-1])
            self.assertGreater(report['modules_imported'],20)
            self.assertTrue(report['actual_grid_generated'])
            self.assertFalse(report['tests_directory_present'])
            if os.environ.get('TEST_DATABASE_URL'):
                self.assertTrue(report['application_lifespan_verified'])


if __name__=='__main__':unittest.main()
