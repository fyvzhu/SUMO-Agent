import json
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from test_network_flow_v2 import plan, Manager
from structured_fakes import StructuredFakeListChatModel
from backend.engine.builder import build_dialogue_engine
from backend.domain.messages import UserMessage, MessageType
from backend.domain.state import DialogueState


class PlaceConfirmationTests(unittest.IsolatedAsyncioTestCase):
    async def send(self,engine,state,text):
        return await engine.handle_dialogue(state,UserMessage(state.user_id,str(uuid4()),MessageType.TEXT,text=text))

    async def test_resolved_place_bbox_is_shown_before_confirm_and_reused(self):
        manager = Manager()
        engine = build_dialogue_engine(job_manager=manager,llm=StructuredFakeListChatModel(responses=[plan({'area_mode':'place_area','location':'北京市东城区'})]))
        state = DialogueState('place')
        with patch('backend.task.action.sumo.generate_real_network.resolve_place_area',new=AsyncMock(return_value=([116.39,39.90,116.40,39.91],{'display_name':'北京市东城区'}))) as resolve:
            response = await self.send(engine,state,'按地名生成东城区路网')
            self.assertEqual(1,resolve.await_count)
            self.assertEqual([116.39,39.90,116.40,39.91],state.active_task.slots['bbox'])
            self.assertIn('116.39','\n'.join(m.text or '' for m in response.messages))
            self.assertEqual([],manager.calls)
            await self.send(engine,state,'确认')
            self.assertEqual(1,resolve.await_count)
            self.assertEqual(state.sessions[-1].turns[0].bot_messages[-1].text,response.messages[-1].text)
            self.assertEqual([116.39,39.90,116.40,39.91],manager.calls[0]['parameters']['bbox'])

    async def test_geocoder_handles_empty_connection_error_and_retries_once(self):
        import httpx
        from backend.infrastructure.sumo import real_network as rn
        candidate = {'boundingbox':['1','2','3','4']}
        with patch.object(rn.asyncio,'sleep',new_callable=AsyncMock), patch.object(rn,'_request',
                side_effect=[httpx.ConnectError(''),json.dumps([candidate]),httpx.ConnectError(''),httpx.ConnectError('')]) as request:
            box, _ = await rn.resolve_place_area(None,'某区')
            self.assertEqual([3,1,4,2],box)
            with self.assertRaisesRegex(RuntimeError,'无法连接服务.*ConnectError'):
                await rn.resolve_place_area(None,'某区')
            self.assertEqual(4,request.await_count)

    async def test_ambiguous_place_returns_to_collection_without_submitting(self):
        manager = Manager()
        engine = build_dialogue_engine(job_manager=manager,llm=StructuredFakeListChatModel(responses=[plan({'area_mode':'place_area','location':'同名地点'})]))
        state = DialogueState('ambiguous')
        with patch('backend.task.action.sumo.generate_real_network.resolve_place_area',new=AsyncMock(side_effect=ValueError('多个候选，请补充城市'))):
            response = await self.send(engine,state,'下载这个地名路网')
        self.assertIn('多个候选','\n'.join(m.text or '' for m in response.messages))
        self.assertEqual('collect_place',state.active_task.step_id)
        self.assertEqual([],manager.calls)

if __name__ == '__main__': unittest.main()
