from pathlib import Path
from backend.engine.dialogue_engine import DialogueEngine
from backend.plan.planner import TurnPlanner
from backend.plan.agent import TaskAgent
from backend.chitchat.handler import ChitChatHandler
from backend.task.handler import TaskHandler
from backend.task.flow.loader import FlowLoader
from backend.plan.turn_validator import TurnPlanValidator
from backend.clarify.responder import ClarifyResponder
from backend.task.command.processor import CommandProcessor
from backend.task.action.builder import build_action_runner
from backend.task.flow.executor import FlowExecutor
from backend.chitchat.responder import ChitChatResponder

# 真正加载YAML
PROJECT_DIR = Path(__file__).resolve().parents[1]
FLOW_CONFIG_DIR = PROJECT_DIR / "flow_config"
FLOW_CONFIG_FILES = ["system_flows.yml", "user_flows.yml"]


def build_dialogue_engine(job_manager=None, *, planner=None, llm=None,
                          flow_files=None, extra_actions=(), policies=None):
    from backend.task.flow.policies import default_policies
    policies = policies if policies is not None else default_policies()
    action_runner = build_action_runner(job_manager=job_manager, extra_actions=extra_actions)
    flow_list = FlowLoader().load_many(flow_files or [FLOW_CONFIG_DIR / name for name in FLOW_CONFIG_FILES],
                                      action_names=action_runner.registry.names)
    for flow in flow_list.flows:
        policies.get(flow)  # Fail at startup for an unregistered domain policy.
    validator = TurnPlanValidator(policies)
    planner = planner or TurnPlanner(llm=llm, validator=validator)
    agent = TaskAgent(planner, job_manager) if callable(getattr(planner, 'decide', None)) else None
    return DialogueEngine(
        turn_planner=planner,
        turn_validator=validator,
        clarify_responder=ClarifyResponder(),
        task_handler=TaskHandler(flows=flow_list,
                                 processor=CommandProcessor(policies),
                                 action_runner=action_runner,
                                 flow_executor=FlowExecutor(policies, agent=agent)
                                 ),
        chit_chat_handler=ChitChatHandler(responder=ChitChatResponder(llm=llm)),
        job_manager=job_manager
    )
