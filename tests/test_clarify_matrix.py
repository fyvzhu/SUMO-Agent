"""Offline sanity tests for the comparison. No API calls, jobs or database access."""
import unittest
from clarify_adaptive import tools, prepare, FILE_KEYS
from clarify_execute import REG, matrix, RUN, DATA, S, R, NQ, NE, TE, TQ, V, turns, bind, normalized
from typing import get_args

@unittest.skipUnless((RUN/'fixture.json').is_file(), 'run clarify_cases.py first')
class MatrixTest(unittest.TestCase):
    def test_skill_and_operation_coverage(self):
        cases=list(matrix().values())
        from backend.skill_runtime.registry import SkillSpec, GuideSpec, GUIDES
        self.assertEqual({k for k, v in REG._specs.items() if isinstance(v, GuideSpec)}, set(GUIDES))
        self.assertEqual({k for k, v in REG._specs.items() if isinstance(v, SkillSpec)}, {c['skill'] for c in cases})
        self.assertEqual({(x,tuple(sorted(p.items()))) for x,p,_ in tools.values()},
                         {(c['skill'],tuple(sorted((k,v) for k,v in c['params'].items()
                              if k in ('area_mode','operation','method')))) for c in cases})
        for skill in (R,NQ,NE,V,TQ,TE):
            field='area_mode' if skill==R else 'operation'
            modes=set(get_args(REG.get(skill).parameter_model.model_fields[field].annotation))
            if skill==V:
                modes-= {'edit_target','traffic_routes'}  # require prior UI state
            self.assertEqual(modes,{c['params'][field] for c in cases if c['skill']==skill})

    def test_every_trial_can_supply_exact_user_inputs(self):
        for k,c in matrix().items():
            with self.subTest(case=k):
                normalized(c['skill'],bind(c['skill'],c['params'],c['files']))
                self.assertFalse(c['files'].keys()-FILE_KEYS.keys())
                for v in range(1,6):
                    first,pending=prepare(c,v)
                    complete=first+'。'+'。'.join(pending.values())
                    self.assertIn(c['goal'],complete)
                    self.assertIn(c['detail'],complete)
                    for rel in c['files'].values():
                        self.assertTrue((DATA/rel).is_file())
                        self.assertEqual(complete.count(str(DATA/rel)),1)
                    self.assertEqual(bool(pending),v!=5)
if __name__=='__main__':unittest.main()
