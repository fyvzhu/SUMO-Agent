"""Opt-in model contract check. In-memory session, no job manager or submission."""
import asyncio
from backend.agent.dialogue import DialogueEngine
from backend.domain.messages import UserMessage, MessageType
from backend.domain.state import DialogueState


async def main():
    state = DialogueState('probe')
    engine = DialogueEngine()
    result = await engine.handle_dialogue(state, UserMessage(
        'probe','grid-check',MessageType.TEXT,'简化路网 3x3 道路长300米 每方向3车道 输出选默认目录'))
    print(result.messages[0].text)
    assert state.active_task and state.active_task.status == 'waiting_approval'
    assert state.active_task.slots['nx'] == 3 and state.active_task.slots['road_length_m'] == 300


if __name__ == '__main__':
    asyncio.run(main())
