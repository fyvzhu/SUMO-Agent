"""Opt-in provider check. No database access, SUMO jobs or browser session."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from backend.agent.dialogue import DialogueEngine
from backend.domain.state import DialogueState
from backend.domain.messages import FocusedObject, UserMessage, MessageType


async def main():
    inventory = AsyncMock(return_value=[dict(id='grid', filename='grid.net.xml', parameters={})])
    engine = DialogueEngine(job_manager=SimpleNamespace(list_networks=inventory, list_traffic=AsyncMock(return_value=[]), list_jobs=AsyncMock(return_value=[]), upload_store=None))
    state = DialogueState('isolated_local_check')
    state.start_session()
    state.set_focused_object(FocusedObject(id='grid', type='network', title='grid.net.xml'))
    for i, body in enumerate(['我想下载路网', '请先取消任务']):
        msg = UserMessage(state.user_id, str(i), MessageType.TEXT, text=body)
        result = await engine.handle_dialogue(state, msg)
        reply = result.messages[-1]
        print('RESULT', body, [m.text for m in result.messages])
        assert reply.text
        if not i:
            assert state.active_task is None or state.active_task.kind == 'real_network_generation'
            assert not (reply.interaction or {}).get('kind') == 'confirm'
            created = bool(state.active_task)
        else:
            assert not state.active_task
            if created:
                assert 'cancelled' in reply.interaction['events']


if __name__ == '__main__':
    asyncio.run(main())
