"""Run directly from the project root after the agent_feedback fixtures have been built."""
import unittest
import json
from feedback_g import decode, semantic, screen, observations, tools


class DecisionChecks(unittest.TestCase):
    refs={'F1':'街区.net.xml','F2':'早高峰.rou.xml'}

    def propose(self,alias='stat.vehicle_total',ask='',**files):
        return json.dumps(dict(tool=alias,ask=ask,params={},files=files or
            dict(source_file='F1',demand_file='F2')))

    def issue(self,text,raw,refs=None):
        return decode(raw,refs or self.refs,[text],semantic,require_aux=False)[1]

    def test_category(self):
        self.assertTrue(self.issue('我想查询车流',self.propose()))
        self.assertFalse(self.issue('我想查询车流',self.propose('',ask='您希望查询什么？')))

    def test_total_and_unneeded_question(self):
        self.assertFalse(self.issue('查询车辆总数',self.propose()))
        self.assertTrue(self.issue('查询车辆总数',self.propose(ask='还要用什么车流？')))

    def test_bad_reference(self):
        self.assertTrue(self.issue('查询车辆总数',self.propose(source_file='F1',demand_file='F3')))

    def test_detector_conditional_role(self):
        raw=self.propose('gen.detector',source_file='F1',counts='F2')
        self.assertFalse(self.issue('按道路计数生成车流',raw,dict(F1='街区.net.xml',F2='counts.csv')))
        self.assertIn('detectors',self.issue('按检测器计数生成车流',raw,dict(F1='街区.net.xml',F2='计数.csv')))

    def test_auxiliary_not_business(self):
        with self.assertRaisesRegex(ValueError,'needs'):
            decode(self.propose(),self.refs,['查询车辆总数'],screen)
        raw=json.dumps(dict(json.loads(self.propose()),goal_evidence='2',needs=[]))
        users=['查询车辆总数','文件 F2(早高峰.rou.xml)']
        self.assertTrue(decode(raw,self.refs,users,screen)[1])
        self.assertFalse(decode(raw,self.refs,users,semantic,False)[1])

    def test_observed_ids(self):
        self.assertIn('east',observations(self.refs,['道路 east'])['F1']['matched_ids']['edge'])

    def test_wrong_matrix(self):
        raw=self.propose('gen.taz_od',source_file='F1',zones='F2',od_matrix='F2')
        self.assertIn('矩阵',self.issue('交通分区生成车流',raw,dict(F1='街区.net.xml',F2='od.csv')))

    def test_no_parent_traversal(self):
        with self.assertRaises(ValueError):
            observations({'F1':'../unrelated.csv'},[])


if __name__=='__main__':
    unittest.main()
