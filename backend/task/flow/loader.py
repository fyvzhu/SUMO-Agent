from pathlib import Path
from typing import List, Dict, Any
import yaml

from backend.task.flow.flows import FlowsList, FlowSlot, Flow
from backend.task.flow.steps import FlowStep
from backend.task.flow.validation import validate_graphs, validate_response

YAML_PATH = Path(__file__).resolve().parents[2] / "flow_config" / "user_flows.yml"

"""
yaml（多个）--->dict---->数据模型

"""


class FlowLoader:
    """
    流程加载器（加载两个yaml文件）
    """

    def load_many(self, paths: List[Path], *, action_names=None) -> FlowsList:
        flows: List[Flow] = []
        slots: Dict[str, FlowSlot] = {}
        for path in paths:
            # 1. 加载单个yaml文件的flow_list
            single_flows_list = self.load(path)
            # 2. 获取单个yaml的flows
            flows.extend(single_flows_list.flows)
            duplicate_slot_name = set(slots).intersection(single_flows_list.slots)
            if duplicate_slot_name:  # 去重可选(建议做去重)
                duplicates = ", ".join(sorted(duplicate_slot_name))
                raise ValueError(
                    f"Duplicate slot definitions found across flow files: {duplicates}."
                )
            # 更新
            slots.update(single_flows_list.slots)
        result = FlowsList(flows=flows, slots=slots)
        validate_graphs(result, action_names=action_names)
        return result

    def load(self, path: Path) -> FlowsList:
        # 1. 打开文件
        with  open(path, 'r', encoding="utf-8") as f:
            data: Dict[str, Any] = yaml.safe_load(f)

        # 2. 加载slots部分
        slots: Dict[str, FlowSlot] = self._load_slots(data.get('slots', {}))

        # 3. 加载flows部分
        flows = self._load_flows(data.get('flows', {}), slots)

        return FlowsList(slots=slots, flows=flows)

    def _load_slots(self, yaml_slots_data: Dict[str, Any]) -> Dict[str, FlowSlot]:
        """Load named SUMO parameter declarations."""
        slots = {}
        for slot_name, slot_dict in yaml_slots_data.items():
            slots[slot_name] = FlowSlot(
                name=slot_name,
                **slot_dict
            )

        return slots

    def _load_flows(self, yaml_flows_data: Dict[str, Any], slots_definition: Dict[str, FlowSlot]) -> List[Flow]:
        """
        加载流程
        :param yaml_flows_data:
        :param slots_definition:
        :return:
        """
        flows: List[Flow] = []
        for flow_id, flow_dict in yaml_flows_data.items():
            raw_steps = flow_dict.get('steps', [])
            for raw_step in raw_steps:
                if raw_step.get('type') == 'collect':
                    validate_response(raw_step.get('response', {}))
                    validation = raw_step.get('validate') or {}
                    if validation.get('failure_response'):
                        validate_response(validation['failure_response'])
            steps = [FlowStep.from_dict(step) for step in raw_steps]
            flows.append(
                Flow(
                    id=flow_id,
                    description=flow_dict.get('description', ''),
                    name=flow_dict.get('name'),
                    steps=steps,
                    slots=self._select_slots(flow_dict, slots_definition, steps),
                    policy=flow_dict.get('policy'),
                    instructions=flow_dict.get('instructions', ''),
                    output_slots=list(flow_dict.get('output_slots', [])),
                    routable=flow_dict.get('routable', True),

                )
            )

        return flows

    def _select_slots(self, definition, declarations, steps):
        names = definition.get('input_slots')
        if names is None:
            names = list(dict.fromkeys(getattr(step, 'slot_name') for step in steps if hasattr(step, 'slot_name')))
        if not isinstance(names, list) or any(name not in declarations for name in names):
            raise ValueError('Flow input_slots must reference declared slots')
        outputs = definition.get('output_slots', [])
        if not isinstance(outputs, list) or any(not isinstance(name, str) for name in outputs):
            raise ValueError('Flow output_slots must be a list of names')
        return [declarations[name] for name in names]


if __name__ == '__main__':
    base_path = Path(__file__).parents[2]
    user_flow_path = base_path / 'flow_config' / 'user_flows.yml'
    system_flow_path = base_path / 'flow_config' / 'system_flows.yml'
    loader = FlowLoader()
    flows_list = loader.load_many([user_flow_path, system_flow_path])
    print(flows_list)
