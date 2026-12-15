from backend.task.action.runner import ActionRunner
from backend.task.action.registry import ActionRegistry
from backend.task.action.builtin.listener import ActionListener
from backend.task.action.builtin.response import ActionResponse
from backend.task.action.sumo.generate_real_network import (GenerateRealNetwork, PrepareNetworkSummary,
    ConfirmNetworkGeneration, CancelNetworkGeneration)
from backend.task.action.sumo.network_operations import PrepareNetworkOperation, ExecuteNetworkQuery, ConfirmNetworkEdit
from backend.task.action.sumo.traffic import PrepareTraffic,ConfirmTraffic


def build_action_runner(job_manager=None, *, extra_actions=()) -> ActionRunner:
    runner = ActionRunner(ActionRegistry())
    for action in (ActionListener(), ActionResponse(), PrepareNetworkSummary(job_manager), ConfirmNetworkGeneration(),
                   CancelNetworkGeneration(), GenerateRealNetwork(job_manager), PrepareNetworkOperation(job_manager),
                   ExecuteNetworkQuery(job_manager), ConfirmNetworkEdit(job_manager),PrepareTraffic(job_manager),ConfirmTraffic(job_manager)):
        runner.registry.register(action)
    for action in extra_actions:
        runner.registry.register(action)
    return runner
