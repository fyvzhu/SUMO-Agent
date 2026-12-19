"""Test-only provider adapter: internal-plan fixtures become typed tool responses.

Production never imports this module. Malformed fixtures are not repaired; they
reach the same strict schema validation as malformed real provider arguments.
"""
import json

from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage
from langchain_core.output_parsers import JsonOutputParser
from langchain_core.runnables import RunnableLambda


def tool_arguments(data, schema):
    if not isinstance(data, dict) or set(data) - {'task', 'chitchat'}:
        return data
    task = data.get('task')
    if task is not None and (not isinstance(task, dict) or set(task) != {'commands'} or not isinstance(task['commands'], list)):
        return data
    if data.get('chitchat') is not None and data['chitchat'] != {}:
        return data
    commands = []
    for item in task['commands'] if task else []:
        if not isinstance(item, dict):
            return data
        command = dict(item)
        if command.get('command') == 'set_slots' and isinstance(command.get('slots'), dict):
            declarations = schema.model_json_schema()['$defs']['SlotUpdates']['properties']
            command['slots'] = {**dict.fromkeys(declarations), **command['slots']}
        if command.get('command') == 'resume_flow':
            command.setdefault('flow', None)
        commands.append(command)
    return {'routes': (['task'] if task is not None else []) + (['chitchat'] if data.get('chitchat') is not None else []),
            'commands': commands}


class StructuredFakeListChatModel(FakeListChatModel):
    role_responses: dict[str, list[dict]] = {}

    def with_structured_output(self, schema, *, method, strict, include_raw):
        assert method == 'function_calling' and strict is True and include_raw is True
        def parse(message):
            raw = message
            try:
                arguments = tool_arguments(JsonOutputParser().invoke(message), schema)
                raw = AIMessage(content='', tool_calls=[{'name': schema.__name__, 'args': arguments, 'id': 'fake-plan'}])
                parsed = schema.model_validate(arguments)
                return {'raw': raw, 'parsed': parsed, 'parsing_error': None}
            except (ValueError, TypeError, KeyError) as exc:
                return {'raw': raw, 'parsed': None, 'parsing_error': exc}
        if schema.__name__ in ('AgentDecision', 'Review', 'Analysis', 'SpecialistReview', 'Clarification'):
            def respond(prompt):
                queue = self.role_responses.get(schema.__name__)
                if queue:
                    data = queue.pop(0)
                elif schema.__name__ == 'SpecialistReview':
                    data = dict(accept=True, corrections=None, clear=[])
                elif schema.__name__ == 'Clarification':
                    missing = json.loads(prompt.messages[-1].content)['missing']
                    slot = next(iter(missing))
                    data = dict(slot=slot, question=missing[slot])
                else:
                    data = dict(action='finish', steps=[], slot=None, question=None)
                return parse(AIMessage(content=json.dumps(data, ensure_ascii=False)))
            return RunnableLambda(respond)
        return self | RunnableLambda(parse)
