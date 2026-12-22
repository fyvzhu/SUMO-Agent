import asyncio
import json
from backend.config.config import settings
from backend.infrastructure.logging import logger
from backend.simulation.output_paths import OutputStore
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert
from backend.domain.state import DialogueState
from backend.persistence.models.dialogue_state_record import DialogueStateRecord
from backend.simulation.resources import owner_key


class DialogueStateRepository:

    def __init__(self, session: AsyncSession):
        self.session = session

    async def load(self, user_id: str) -> DialogueState:
        """
        读操作
        :return:
        """

        # 1. 定义sql
        sql = select(DialogueStateRecord).where(DialogueStateRecord.user_id == owner_key(user_id))

        # 2. 执行sql
        result = await self.session.execute(sql)

        # 3. 获取结果
        sate = result.scalar_one_or_none()

        if sate:
            state_dict = json.loads(sate.state_json)
            if state_dict.get('user_id') != user_id:
                raise ValueError('对话记录归属不匹配，拒绝读取。')
            state = DialogueState.from_dict(state_dict)
            if 'last_session_number' not in state_dict:
                # Persist with the next normal save. Read-only requests never rewrite history.
                high = await asyncio.to_thread(OutputStore(settings.output_root).highest_session_number, user_id)
                state.last_session_number = max(state.last_session_number, high)
                logger.info('[会话编号] 已核对历史会话和输出目录，用户={} 最大编号={}',
                            owner_key(user_id)[:12], state.last_session_number)
            return state

        return DialogueState(user_id=user_id)

    async def save(self, dialogue_state: DialogueState):
        """
        写操作(插入、修改)
        传统：插入之前先查询该条件（user_id）对应的记录是否存在，如果不存在 则插入，反之修改
        进阶：负责将插入sql直接升级为修改sql(主键重复机制判断)
        :return:
        """

        # 1. 得到DialogueState的json字符串
        state_json: str = json.dumps(dialogue_state.to_dict(), ensure_ascii=False)

        # 2. 定义插入的sql语句
        insert_stmt = insert(DialogueStateRecord).values(
            user_id=owner_key(dialogue_state.user_id), state_json=state_json
        )

        # 3. 升级update语句的sql
        update_stmt = insert_stmt.on_duplicate_key_update(
            state_json=insert_stmt.inserted.state_json
        )

        # 4. 执行sql
        await  self.session.execute(update_stmt)

        # 5. 提交
        await self.session.commit()
