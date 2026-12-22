"""Scripted API boundary. Exercises real tool disclosure, validation and persistence."""
from collections import deque
from uuid import uuid4
from langchain_core.messages import AIMessage
from langchain_core.language_models import BaseChatModel
from langchain_core.outputs import ChatResult, ChatGeneration
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

SIMPLE = 'simplified-network-generation-skill'
REAL = 'real-network-generation-skill'


def select(name, operation='undetermined', intent='continue'):
    return [('read_file', dict(file_path=f'/skills/{name}/SKILL.md')), ('select_task', dict(
        name=name, operation=operation, intent=intent))]


def reply(text, tool='answer'):
    return tool, dict(markdown=text)


def present(markdown, *labels):
    return 'ask_clarification', dict(reason='method_selection', markdown=markdown, labels=list(labels))


class Model(BaseChatModel):
    queue: deque = Field(default_factory=deque)
    calls: list = Field(default_factory=list, exclude=True)
    options: dict = Field(default_factory=dict)

    def with_structured_output(self, schema, **kwargs):
        from unittest.mock import AsyncMock
        return AsyncMock(ainvoke=AsyncMock(return_value=schema(verdict='accept')))

    @property
    def _llm_type(self):
        return 'scripted'

    def bind_tools(self, tools, **kw):
        specs = [convert_to_openai_tool(t)['function'] for t in tools]
        self.options = {t['name']:t['parameters'] for t in specs}
        return self

    def _generate(self, messages, **kwargs):
        self.calls.append((self.options, messages))
        self.options = {}
        name, args = self.queue.popleft()
        if name == 'request_confirmation' and 'markdown' in args:
            self.queue.appendleft(reply(args['markdown']))
            args = {}
        msg = AIMessage(content=args['markdown']) if name == 'answer' else AIMessage(
            content='', tool_calls=[dict(name=name,args=args,id=uuid4().hex)])
        return ChatResult(generations=[ChatGeneration(message=msg)])

    async def _agenerate(self, messages, **kwargs):
        return self._generate(messages)
