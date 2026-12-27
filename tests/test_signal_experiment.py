import unittest
from mylight_service import service
from backend.infrastructure.sumo.signals.metrics import compare, ranking_text


class SignalTests(unittest.TestCase):
    def test_strategy_menu(self):
        from types import SimpleNamespace
        from backend.infrastructure.sumo.signals.controllers import user_selection
        task=SimpleNamespace(slots={},objective='分析信号控制策略对拥堵的影响',
            interaction={'slot':'strategies','presented':[dict(updates={'strategies':[k]})
                for k in ['fixed_time','greedy','max_pressure']]})
        self.assertEqual(user_selection(task,'1和3',['all']),['fixed_time','max_pressure'])
        self.assertEqual(user_selection(task,'分析不同信号控制策略的影响',['all']),[])
        self.assertEqual(user_selection(task,'全部',['all']),['fixed_time','greedy','max_pressure'])

    def test_single_seed_contract(self):
        from backend.skill_runtime.signal_models import Experiment
        from backend.infrastructure.sumo.signals.metrics import Measurements
        args = dict(network_id='a', demand_id='b', source_file='in.net.xml', demand_file='in.rou.xml',
                    source_sha256='a'*64, demand_sha256='b'*64, strategies=['fixed_time', 'greedy'])
        params = Experiment(**args)
        self.assertEqual(params.seeds, [42])
        self.assertEqual(params.primary, 'att')
        for seeds in ([], [42, 42], [1000], ['42']):
            with self.subTest(seeds=seeds), self.assertRaises(ValueError):
                Experiment(**args, seeds=seeds)
        episode = dict(seed=42, simulation_seconds=3600, completed_vehicles=1800,
                       ATT=15, AWT=5, AQL=1, **{'Trip Completion Rate': 0.5})
        for episodes in ([], [episode, episode], [dict(episode, seed=1000)]):
            with self.subTest(episodes=episodes), self.assertRaises(ValueError):
                Measurements(episodes=episodes).row('greedy', params)

    def test_single_run_rankings(self):
        rows = [dict(strategy=k, completed_vehicles=30, seed=42, att=a, awt=w, aql=q, completion=c)
                for k,a,w,q,c in [('base',10.004,2,0,1),('a',10.001,3,2,2),('b',10.001,4,3,3)]]
        summary, best = compare(rows,'base','att',1)
        self.assertEqual([(r['strategy'],r['rank']) for r in summary], [('a',1),('b',1),('base',3)])
        self.assertEqual(best,dict(att=['a','b'],awt=['base'],aql=['base'],completion=['b']))
        self.assertIn('并列',ranking_text(dict(primary='att',best_by_metric=best,scene={'multi_green':1},
                                                labels={'a':'A','b':'B'})))
        self.assertIsNone(summary[0]['aql_delta'])
        self.assertAlmostEqual(summary[0]['awt_delta'],50)
        self.assertNotIn('att_std',summary[0])
        summary, _ = compare(rows,'base','completion',1)
        self.assertEqual(summary[0]['strategy'],'b')
        self.assertEqual(summary[0]['completion_delta'],2)
        for n, data in [(0,rows),(1,[rows[0],dict(rows[1],att=None)])]:
            summary, best = compare(data,'base','att',n)
            self.assertEqual(best['att'],[])
            self.assertTrue(all(r['rank'] is None for r in summary))

    def test_offline_single_run_archive_and_report(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from xml.etree import ElementTree as ET
        from backend.agent.signal_report import evidence, render
        from backend.infrastructure.sumo.signals.reports import report
        from backend.infrastructure.sumo.signals.results import import_results
        from mylight_service import bundle, draft
        params = SimpleNamespace(begin=0, end=60, seeds=[42], strategies=['fixed_time','custom_rl'])
        spec = dict(algorithms=params.strategies, begin=0, end=60, seeds=[42], replay_seed=42)
        inputs = dict(network=b'<net><tlLogic id="A"><phase state="Gr"/><phase state="yr"/>'
                              b'<phase state="rG"/></tlLogic></net>', routes=b'<routes/>')
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root/'results.zip'
            archive.write_bytes(bundle(inputs, spec))
            files = {k:root/k for k in [*inputs,'standard','by_seed','summary','experiment','report_md','report_pdf']}
            files['chart'] = root/'chart.png'
            for k, data in inputs.items():
                files[k].write_bytes(data)
            rows, manifest, scene = import_results(archive,'eval_1',params,files,lambda k,ext:root/(k+ext))
            for key in params.strategies:
                self.assertEqual(ET.parse(files['cfg_'+key]).find('random_number/seed').get('value'),'42')
            summary, best = compare(rows,'fixed_time','att',scene['multi_green'])
            info = dict(**vars(params), primary='att', baseline='fixed_time', scene=scene, summary=summary,
                        labels={'fixed_time':'固定配时','custom_rl':'自研模型'}, best_by_metric=best,
                        kinds={'fixed_time':'rule','custom_rl':'rl'}, replay_seed=manifest.replay_seed,
                        timing=dict(total_seconds=3,submit_seconds=1,wait_seconds=1,download_seconds=1,
                                    algorithm_seconds=manifest.elapsed_seconds))
            info['ranking'] = ranking_text(info)
            refs = evidence(info,rows,'')['refs']
            analysis = dict(status='ready', **render(draft(),refs,'att'))
            report(files,info,rows,analysis)
            text = files['report_md'].read_text(encoding='utf8')
            self.assertIn('并列最优',text)
            self.assertIn('种子均为 42',text)
            self.assertNotIn('标准差',text)
            self.assertTrue(files['report_pdf'].read_bytes().startswith(b'%PDF'))
            self.assertTrue(files['chart'].stat().st_size)

    def test_does_not_report_untested_significance(self):
        from backend.agent.signal_report import render
        from mylight_service import draft
        for text in ['行程时间差异具有统计显著性。','等待时间显著降低。']:
            with self.subTest(text=text), self.assertRaisesRegex(ValueError,'unsupported_inference'):
                render(draft().model_copy(update={'chat':text}),{},'att')

    def test_no_speed_or_green_utilization_claim_without_measurements(self):
        from backend.agent.signal_report import render
        from mylight_service import draft
        for sentence in ['未牺牲单车行驶速度。','提高了绿灯利用率。']:
            with self.subTest(sentence=sentence), self.assertRaisesRegex(ValueError,'unobserved_metric'):
                render(draft().model_copy(update={'chat':sentence}),{},'att')

    def test_reference_unit_is_displayed_once(self):
        from backend.agent.signal_report import render
        from mylight_service import draft
        text='种子 {seed} 下到达 {s1.arrived}辆。'
        report=draft().model_copy(update={k:text if isinstance(v,str) else [text] for k,v in draft().model_dump().items()})
        self.assertEqual(render(report,{'seed':'42','s1.arrived':'10 辆'},'att')['comparison'][0],
                         '种子 42 下到达 10 辆。')

    def test_unverified_numbers_or_unknown_references_are_rejected(self):
        from backend.agent.signal_report import render
        from mylight_service import draft
        for v in ['凭空提高了80%', '少了三十秒', '相差{s2.invalid}', '参考[数据](https://example.com)', '没有证据']:
            refs = {'s1.att':'12 秒','s2.att':'13 秒','s2.completion':'1.00 辆/秒','total':'3 秒'}
            with self.subTest(v=v), self.assertRaises(ValueError):
                render(draft().model_copy(update={'comparison': [v]}), refs, 'att')

    def test_first_page_keeps_chart_and_table_together(self):
        from PIL import Image
        from backend.infrastructure.sumo.signals.reports import Section, pdf_pages
        blocks = [Section('核心发现',['数据对比。'*25]),
                  Section('核心指标',['实验条件。'*10,'统计口径。'*10],table=[['排名','策略','行程','等待','排队','完成率']]*4),
                  Section('策略对比图',['绿色表示该指标最优。'],image='chart.png')]
        picture = Image.new('RGB',(1420,900),'#cc8800')
        pages = pdf_pages('分析报告',blocks,picture)
        self.assertEqual(len(pages),1)
        self.assertEqual(pages[0].getpixel((600,1400)),(204,136,0))

    def test_frozen_numbers_and_unknown_algorithm(self):
        from types import SimpleNamespace
        from backend.infrastructure.sumo.signals.controllers import Algorithm, resolve, user_selection
        catalog={k:Algorithm(id=k,name=k,kind='rl') for k in ['b','c','a']}
        task=SimpleNamespace(slots={},objective='对比信号策略',
            interaction={'slot':'strategies','presented':[dict(updates={'strategies':[k]}) for k in ['a','b']]})
        self.assertEqual(resolve(user_selection(task,'全部',['all']),catalog),['a','b'])
        with self.assertRaises(ValueError):
            resolve(['a','offline'],catalog)
        with self.assertRaises(ValueError):
            user_selection(task,'1和3',['a','c'])

    def test_only_valid_optional_metrics_and_completion_units(self):
        from types import SimpleNamespace
        from backend.infrastructure.sumo.signals.metrics import Measurements
        from backend.agent.signal_report import evidence
        params=SimpleNamespace(begin=0,end=10,seeds=[42])
        rows=[]
        for key,count in [('a',0),('b',2)]:
            ep=dict(ATT=0,AWT=0,AQL=1,Speed=3,seed=42,completed_vehicles=count,simulation_seconds=10,
                    **{'Trip Completion Rate':count/10,'Trip Delay':2})
            rows.append(Measurements(episodes=[ep]).row(key,params))
        summary,best=compare(rows,'a','att',1)
        info=dict(**vars(params),baseline='a',primary='att',summary=summary,best_by_metric=best,ranking='无法排名',
                  scene={},labels={'a':'A','b':'B'},kinds={'a':'rule','b':'rl'},
                  timing=dict(total_seconds=2,submit_seconds=1,wait_seconds=1,download_seconds=0,algorithm_seconds={}))
        refs=evidence(info,rows,'关心吞吐量')['refs']
        self.assertNotIn('s1.att',refs)
        self.assertNotIn('s1.trip_delay',refs)
        self.assertNotIn('s2.att.delta',refs)
        self.assertEqual(refs['s2.completion.delta'],'0.2000 辆/秒')
        self.assertEqual(refs['s2.speed'],'3.00 米/秒')
        self.assertEqual(refs['s2.trip_delay'],'2.00 秒')

class ReportNotification(unittest.IsolatedAsyncioTestCase):
    async def test_uses_verified_summary_without_second_request_and_keeps_session_context(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from backend.agent.runtime import Agent
        session=SimpleNamespace(checkpoint={})
        state=SimpleNamespace(current_session=lambda:session)
        info=dict(primary='att',baseline='base',labels={'base':'基准'},summary=[{'att':11}],
                  source_file='private.net.xml',analysis=dict(status='ready',chat='本次结果仅适用于给定车流。'))
        event=dict(job_id='job',status='SUCCESS',result=dict(type='experiment',metadata=dict(experiment=info)))
        agent=Agent()
        agent.model=Mock(side_effect=AssertionError('second generation'))
        message=await agent.run(None,state,terminal=event)
        self.assertEqual(message.text,info['analysis']['chat'])
        self.assertEqual(session.checkpoint['messages'][-1]['content'],message.text)
        self.assertNotIn('private.net.xml',str(session.checkpoint))
        self.assertIn('11',str(session.checkpoint))


class RemoteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from unittest.mock import patch
        from mylight_service import draft
        self.generate = self.enterContext(patch('backend.agent.signal_report.generate',return_value=draft()))
        import tempfile
        from pathlib import Path
        from backend.infrastructure.artifacts import file_sha256
        from backend.skill_runtime.runtime import SkillRuntime
        self.runtime=SkillRuntime(Path(__file__).resolve().parents[1]/'backend/sumo_skills')
        work=tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root=Path(work.name)
        grid=await self.runtime.invoke('simplified-network-generation-skill',
            dict(nx=3,ny=3,lanes=1,road_length_m=100),self.root/'grid')
        net=grid.artifacts['network']
        demand=self.root/'in.rou.xml'
        demand.write_text('<routes><route id="r" edges="left1A1 A1B1 B1C1 C1right1"/>'
            '<flow id="f" route="r" begin="10" end="60" number="10"/></routes>')
        self.data=dict(source_file=str(net),demand_file=str(demand),network_id='a',demand_id='b',
            source_sha256=file_sha256(net),demand_sha256=file_sha256(demand),
            strategies=['fixed_time','custom_rl'],begin=10,end=170)

    async def test_upload_timing_report_and_native_playback(self):
        import subprocess,json
        from xml.etree import ElementTree as ET
        from backend.infrastructure.sumo.environment import find_binary
        events=[]
        async def progress(text):
            events.append(text)
        with service() as server:
            result=await self.runtime.invoke('signal-control-skill',self.data,self.root/'out',progress=progress)
            self.assertEqual(server.files['routes'],(self.root/'in.rou.xml').read_bytes())
            self.assertEqual(server.spec['scene_mode'],'external')
            self.assertEqual(server.spec['seeds'],[42])
            self.assertEqual(server.spec['replay_seed'],42)
            self.assertTrue(server.token)
        self.assertTrue(any('自研模型已完成' in str(e) for e in events))
        files=result.artifacts
        exp=json.loads(files['experiment'].read_text(encoding='utf8'))
        self.assertEqual(len(exp['runs']),2)
        self.assertEqual(exp['summary'][1]['completion'],1.5)
        self.assertEqual(exp['best_by_metric']['att'],self.data['strategies'])
        self.assertIn('并列',exp['ranking'])
        timing=exp['timing']
        self.assertGreaterEqual(timing['wait_seconds'],.02)
        self.assertAlmostEqual(timing['total_seconds'],sum(timing[k+'_seconds'] for k in ('submit','wait','download')),places=3)
        self.assertEqual(timing['algorithm_seconds']['custom_rl'],1.25)
        report=files['report_md'].read_text(encoding='utf8')
        self.generate.assert_awaited_once()
        evidence = self.generate.await_args.args[0]
        self.assertEqual(evidence['scene']['flow'],1)
        self.assertEqual(len(evidence['runs']),2)
        self.assertNotIn('source_file',evidence)
        self.assertEqual(exp['analysis']['chat'],result.metadata['experiment']['analysis']['chat'])
        self.assertNotIn(exp['analysis']['chat'],report)
        self.assertIn('| 策略 |',report)
        self.assertIn('- '+exp['analysis']['recommendation'][0],report)
        self.assertIn('- '+exp['analysis']['recommendation'][1],report)
        self.assertIn(exp['analysis']['summary'],report)
        self.assertIn('固定配时为10.00 秒', report)
        self.assertNotIn('{s1.',report)
        self.assertIn('远程调用',report)
        self.assertIn('辆/秒',report)
        self.assertIn('自研模型',report)
        self.assertTrue(files['report_pdf'].read_bytes().startswith(b'%PDF'))
        for key in self.data['strategies']:
            cfg=ET.parse(files['cfg_'+key])
            self.assertEqual(cfg.find('random_number/seed').get('value'),'42')
            event=self.root/'event.add.xml'
            trace=self.root/'states.xml'
            event.write_text(f'<additional><timedEvent type="SaveTLSStates" dest="{trace}"/></additional>')
            extra=cfg.find('input/additional-files')
            extra.set('value',extra.get('value')+','+str(event))
            test_cfg=files['cfg_'+key].with_name('trace.sumocfg')
            cfg.write(test_cfg)
            cmd=[str(find_binary('sumo','')),'-c',str(test_cfg),'--no-step-log','--summary-output',str(self.root/'summary.xml')]
            subprocess.run(cmd,check=True,capture_output=True,timeout=15)
            self.assertIn('inserted="10"',(self.root/'summary.xml').read_text())
            programs={l.get('id'):[p.get('state') for p in l.findall('phase')]
                      for l in ET.parse(files['network']).findall('tlLogic')}
            states=ET.parse(trace).findall('tlsState')
            self.assertEqual(len(states),160*len(programs))
            for s in states:
                t=float(s.get('time'))-10
                self.assertEqual(s.get('state'),programs[s.get('id')][0 if t<8 else 1 if t<11 else 2])

    async def test_bad_citations_repair_without_resubmitting(self):
        from mylight_service import draft
        self.generate.side_effect=[draft().model_copy(update={'comparison':['引用{s9.att}']}),draft()]
        self.data['objective']='重点比较行程时间'
        with service() as server:
            result=await self.runtime.invoke('signal-control-skill',self.data,self.root/'repair')
        self.assertNotIn('objective',server.spec)
        self.assertEqual(self.generate.await_count,2)
        data,feedback=self.generate.await_args.args
        self.assertIn('unknown_reference',feedback)
        self.assertEqual(data['objective'],self.data['objective'])
        self.assertEqual(result.metadata['experiment']['analysis']['status'],'ready')

    async def test_model_failure_preserves_metrics_and_replay(self):
        import json
        self.generate.side_effect = TimeoutError('private error detail')
        with service():
            result=await self.runtime.invoke('signal-control-skill',self.data,self.root/'out')
        files=result.artifacts
        exp=json.loads(files['experiment'].read_text(encoding='utf8'))
        self.assertEqual(exp['analysis']['status'],'unavailable')
        self.assertEqual(len(exp['runs']),2)
        self.assertTrue(files['cfg_fixed_time'].is_file())
        report=files['report_md'].read_text(encoding='utf8')
        self.assertIn('未生成',report)
        self.assertNotIn('private error',report)
        self.assertNotIn('建议结合',report)

    async def test_invalid_remote_artifacts_not_published(self):
        for fault in ('escape','changed','missing_tls','seed','duplicate','nan','failed','rate'):
            with self.subTest(fault=fault), service(fault):
                with self.assertRaises((ValueError,RuntimeError)):
                    await self.runtime.invoke('signal-control-skill',self.data,self.root/fault)
                self.assertEqual([p.name for p in (self.root/fault).iterdir()],['manifest.json'])

    async def test_catalog_config_and_disabled(self):
        from unittest.mock import patch
        from backend.config.config import settings
        from backend.infrastructure.sumo.signals.remote import catalog
        with patch.dict(vars(settings),mylight_base_url=''):
            with self.assertRaisesRegex(ValueError,'MYLIGHT_BASE_URL'):
                await catalog()
        with service() as server:
            self.assertNotIn('offline',await catalog())
            with self.assertRaisesRegex(ValueError,'下线'):
                await self.runtime.invoke('signal-control-skill',dict(self.data,strategies=['offline','fixed_time']),
                                          self.root/'disabled')
            self.assertIsNone(server.spec)

    async def test_cancel_during_remote_acceptance(self):
        import asyncio
        cancel=asyncio.Event()
        with service('slow_submit') as server:
            job=asyncio.create_task(self.runtime.invoke('signal-control-skill',self.data,self.root/'accept',
                                                        cancel_event=cancel))
            for _ in range(120):
                if server.spec:
                    break
                await asyncio.sleep(.02)
            self.assertIsNotNone(server.spec)
            cancel.set()
            with self.assertRaises(asyncio.CancelledError):
                await job
            self.assertEqual(server.deleted,'/v1/evaluations/eval_1')

    async def test_cancel_remote(self):
        import asyncio
        cancel=asyncio.Event()
        with service('wait') as server:
            async def progress(text):
                if '自研模型已完成' in str(text):
                    cancel.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(self.runtime.invoke('signal-control-skill',self.data,self.root/'cancel',
                    cancel_event=cancel,progress=progress),5)
            self.assertEqual(server.deleted,'/v1/evaluations/eval_1')
