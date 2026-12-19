import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, Any
from backend.domain.contexts import TaskContext, SystemContext
from backend.domain.messages import FocusedObject, UserMessage, BotMessage


@dataclass(slots=True)
class Turn:
    """
    本轮对话的对象
    """
    turn_id: str
    user_message: UserMessage
    bot_messages: list[BotMessage]
    notifications: list[BotMessage] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "notifications": [m.to_dict() for m in self.notifications],
            "user_message": self.user_message.to_dict(),
            "bot_messages": [bot_message.to_dict() for bot_message in self.bot_messages]
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Turn":
        return cls(
            turn_id=data['turn_id'],
            notifications=[BotMessage.from_dict(m) for m in data.get('notifications',[])],
            user_message=UserMessage.from_dict(data['user_message']),
            bot_messages=[BotMessage.from_dict(bot_msg_dict) for bot_msg_dict in data['bot_messages']]
        )


@dataclass(slots=True)
class Session:
    """
    会话信息
    """
    session_id: str  # 会话ID(标识)
    started_at: float  # 会话开启的时间（根据session时间做各种各样的统计）
    last_activity_at: float  # 最后一次活动的时间戳，用来判断超时
    closed_at: float | None = None  # session是否关闭了(有值：session关 没值：session没关)
    turns: list[Turn] = field(default_factory=list)  # 当前会话的多轮
    title: str = '新会话'
    context: dict = field(default_factory=dict)
    number: int = 0

    @property
    def label(self):
        return f'session_{self.number:03d}'

    @property
    def output_folder(self):
        from datetime import datetime
        from backend.infrastructure.artifacts import SHANGHAI, STAMP_FORMAT
        stamp = datetime.fromtimestamp(self.started_at, SHANGHAI).strftime(STAMP_FORMAT)
        return f'{self.label}_{stamp}'

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id, "number": self.number,
            "started_at": self.started_at,
            "last_activity_at": self.last_activity_at,
            "closed_at": self.closed_at,
            "turns": [turn.to_dict() for turn in self.turns],
            "title":self.title, "context":self.context
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Session":
        return cls(
            session_id=data['session_id'], number=data.get('number', 0),
            started_at=data['started_at'],
            last_activity_at=data['last_activity_at'],
            closed_at=data.get('closed_at'),
            turns=[Turn.from_dict(turn_dict) for turn_dict in data.get('turns',[])],
            title=data.get('title','新会话'),context=data.get('context',{})
        )


@dataclass(slots=True)
class DialogueState:
    user_id: str  # 必须传入
    active_task: TaskContext | None = None  # 当前执行的业务任务
    paused_tasks: list[TaskContext] = field(default_factory=list)  # 当期暂停的业务任务（多个）
    active_system_task: SystemContext | None = None  # 当前执行的系统流程
    focused_object: FocusedObject | None = None
    sessions: list[Session] = field(default_factory=list)  # 当前用户的所有回话都存储起来
    current_session_id: str | None = None  # 当前用户的session的sessionID
    last_session_start: float = 0.0
    last_session_number: int = 0
    pending_turn: Turn | None = None  # turn会话的暂存区（变量：内存中缓冲区） 不会持久化

    def to_dict(self) -> Dict[str, Any]:
        return {
            "user_id": self.user_id,
            "active_task": self.active_task.to_dict() if self.active_task else None,
            "paused_tasks": [paused_task.to_dict() for paused_task in self.paused_tasks],
            "active_system_task": self.active_system_task.to_dict() if self.active_system_task else None,
            "focused_object": self.focused_object.to_dict() if self.focused_object else None,
            "last_session_start": self.last_session_start,
            "last_session_number": self.last_session_number,
            "sessions": [session.to_dict() for session in self.sessions],
            "current_session_id": self.current_session_id
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DialogueState":
        return cls(
            user_id=data['user_id'],
            active_task=TaskContext.from_dict(data['active_task']) if data.get('active_task') else None,
            paused_tasks=[TaskContext.from_dict(paused_task_dict) for paused_task_dict in data['paused_tasks']],
            active_system_task=SystemContext.from_dict(data['active_system_task']) if data.get(
                'active_system_task') else None,
            focused_object=FocusedObject.from_dict(data['focused_object']) if data.get('focused_object') else None,
            last_session_start=data.get('last_session_start',0.0),
            last_session_number=data.get('last_session_number', 0),
            sessions=[Session.from_dict(session_dict) for session_dict in data['sessions']],
            current_session_id=data.get('current_session_id'),
            pending_turn=Turn.from_dict(data['pending_turn']) if data.get('pending_turn') else None
        )

    def __post_init__(self):
        for session in self.sessions:
            self.last_session_start = max(self.last_session_start, session.started_at)
            self.last_session_number = max(self.last_session_number, session.number)
        for session in self.sessions:
            if not session.number:
                self.last_session_number += 1
                session.number = self.last_session_number

    def recent_sessions(self):
        return sorted(self.sessions, key=lambda s: (s.last_activity_at, s.number), reverse=True)

    def available_number(self):
        if len(self.sessions) >= 100:
            raise ValueError('已达到 100 个会话上限，请先删除不需要的会话。已生成的文件将保留。')
        return self.last_session_number + 1

    # --------------任务相关--------------------------

    def start_active_system_task(self, active_system_task: SystemContext):
        """
        开启系统流程
        :param active_system_task:
        :return:
        """
        self.active_system_task = active_system_task

    def end_active_system_task(self):
        """
        结束系统流程
        :return:
        """
        self.active_system_task = None

    def start_active_task(self, active_task: TaskContext):
        """
        开启业务任务
        :param active_task:
        :return:
        """
        self.active_task = active_task

    def end_active_task(self):
        """
        结束业务任务
        :return:
        """
        self.active_task = None

    def interrupted_active_task(self):
        """
        中断活跃任务
        :return:
        """

        self.paused_tasks.append(self.active_task)
        self.active_task = None

    def resumed_active_task(self, flow_id: str | None = None, task_id: str | None = None) -> bool:
        """
        恢复业务任务:流程ID
        :return: 要不恢复成功 要不就是回复失败
        """

        # 1. 判断栈中是否存在中断的业务任务
        if not self.paused_tasks:
            return False

        # 2. 判断业务流程ID 是否存在
        for i in range(len(self.paused_tasks)-1,-1,-1):
            task = self.paused_tasks[i]
            if (not flow_id or task.flow_id==flow_id) and (not task_id or task.task_id==task_id):
                # Explicit resume commands resolve the target task ID before restoring it.
                if task.resume_on_request and not task_id:
                    return False
                task.resume_on_request = False
                self.active_task = self.paused_tasks.pop(i)
                return True
        return False

    # --------------槽位相关--------------------------
    def set_slots(self, slots: Dict[str, Any]):
        """
        设置槽位
        :param slots:
        :return:
        """
        if self.active_task is not None:
            self.active_task.slots.update(slots)

    def remove_slot(self, slot_name: str):
        """
        移除槽位
        :param slot_name: 移除的槽位名
        :return:
        """
        self.active_task.slots.pop(slot_name)

    # --------------当前信息（当前任务、当前session）--------------------------
    def current_active_task(self):
        """
        当前正在执行的任务（系统流程、业务任务）
        先获取系统流程 如果获取不到 获取业务任务
        :return:
        """

        return self.active_system_task or self.active_task

    def current_session(self) -> Session | None:
        """
        返回当前session
        :return:
        """
        for session in self.sessions:
            if session.session_id == self.current_session_id:
                return session

        return None

    # --------------session相关的--------------------------
    def start_session(self):
        """
        开启session
        :return:
        """

        now = time.time()
        # The Windows clock can return the same timestamp on consecutive creates.
        # Keep the last stamp even after deletion so a reused label has its own directory.
        number = self.available_number()
        self.last_session_start = max(now, self.last_session_start + .000002)
        session = Session(session_id=str(uuid.uuid4()), number=number, started_at=self.last_session_start, last_activity_at=now)
        self.sessions.append(session)
        self.last_session_number = number
        self.current_session_id = session.session_id

    def _snapshot_session(self):
        current=self.current_session()
        if current is not None:
            current.context={
                'active_task':self.active_task.to_dict() if self.active_task else None,
                'paused_tasks':[task.to_dict() for task in self.paused_tasks],
                'active_system_task':self.active_system_task.to_dict() if self.active_system_task else None,
                'focused_object':self.focused_object.to_dict() if self.focused_object else None}

    def new_session(self):
        self.available_number()
        self._snapshot_session()
        self.reset_running_state_for_new_session()
        self.start_session()
        return self.current_session()

    def select_session(self,session_id):
        target=next((s for s in self.sessions if s.session_id==session_id),None)
        if target is None:
            raise ValueError('会话不存在，或不属于当前用户。')
        if self.current_session_id!=session_id:
            self._snapshot_session()
            self.reset_running_state_for_new_session()
            snapshot=target.context
            self.active_task=TaskContext.from_dict(snapshot['active_task']) if snapshot.get('active_task') else None
            self.paused_tasks=[TaskContext.from_dict(value) for value in snapshot.get('paused_tasks',[])]
            self.active_system_task=SystemContext.from_dict(snapshot['active_system_task']) if snapshot.get('active_system_task') else None
            self.focused_object=FocusedObject.from_dict(snapshot['focused_object']) if snapshot.get('focused_object') else None
            self.current_session_id=session_id
        return target

    def expire_session(self, now):
        self.available_number()
        current=self.current_session()
        if current is not None:
            current.closed_at=now
            current.context={}
        self.reset_running_state_for_new_session()
        self.current_session_id=None
        self.start_session()

    def delete_session(self, session_id):
        target=next((s for s in self.sessions if s.session_id==session_id),None)
        if target is None:
            raise ValueError('会话不存在，或不属于当前用户。')
        active=self.current_session_id==session_id
        self.sessions.remove(target)
        if active:
            self.reset_running_state_for_new_session()
            self.current_session_id=None
            if self.sessions:
                self.select_session(self.recent_sessions()[0].session_id)
        if not self.sessions:
            self.start_session()

    def close_session(self):
        if self.current_session() is not None:
            # 1. 修改session的时间closed_at
            self.current_session().closed_at = time.time()
            # 2. 清空当前的session_id
            self.current_session_id = None

    def reset_running_state_for_new_session(self):
        """
        开始新会话前清空本次运行状态
        :return:
        """
        self.active_task = None
        self.active_system_task = None
        self.paused_tasks = []
        self.focused_object = None
        self.pending_turn = None

    # --------------turn相关的--------------------------

    def begin_turn(self, message: UserMessage):
        if self.current_session():
            turn = Turn(turn_id=str(uuid.uuid4()), user_message=message, bot_messages=[])
            self.pending_turn = turn

    def commit_turn(self):
        if self.current_session():
            self.current_session().turns.append(self.pending_turn)
            self.pending_turn = None

    # --------------FocusedObject相关的--------------------------
    def set_focused_object(self, focused_object: FocusedObject):
        self.focused_object = focused_object
