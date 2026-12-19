import importlib
import importlib.util
import sys
import unittest
from dataclasses import fields
from pathlib import Path

from pydantic import ValidationError
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.engine.builder import build_dialogue_engine
from backend.plan.turn_plan import TurnPlan


class TwoTrackSchemaTests(unittest.TestCase):
    def schema(self):
        self.assertIsNotNone(importlib.util.find_spec('backend.plan.schema'), 'Typed decision schema is required')
        self.module = importlib.import_module('backend.plan.schema')
        self.flows = build_dialogue_engine().task_handler.flows
        return self.module.build_decision_schema(self.flows)

    def test_internal_plan_contains_only_task_and_chitchat(self):
        self.assertEqual({'task', 'chitchat'}, {field.name for field in fields(TurnPlan)})

    def test_model_schema_is_flat_and_disallows_track_containers(self):
        schema = self.schema()
        definition = schema.model_json_schema()
        self.assertEqual({'routes', 'commands'}, set(definition['properties']))
        self.assertIs(False, definition['additionalProperties'])
        with self.assertRaises(ValidationError):
            schema.model_validate({'routes': ['chitchat'], 'commands': [], 'task': {'chitchat': {}}})

    def test_typed_slots_preserve_zero_false_and_arrays(self):
        schema = self.schema()
        slots = {key: None for key in schema.model_json_schema()['$defs']['SlotUpdates']['properties']}
        slots.update(area_mode='coordinate_radius', center_lon=0, center_lat=0, radius_km=1,
                     include_pedestrians=False, vehicle_classes=['passenger'])
        decision = schema.model_validate({'routes': ['task'], 'commands': [
            {'command': 'start_flow', 'flow': 'real_network_generation'},
            {'command': 'set_slots', 'slots': slots}]})
        plan = self.module.decision_to_plan(decision)
        self.assertEqual(0, plan.task.commands[1].slots['center_lon'])
        self.assertIs(False, plan.task.commands[1].slots['include_pedestrians'])
        self.assertEqual(['passenger'], plan.task.commands[1].slots['vehicle_classes'])
        self.assertNotIn('bbox', plan.task.commands[1].slots)
        self.assertIsNone(plan.chitchat)

    def test_read_only_confirmation_is_not_advertised_to_model(self):
        schema = self.schema()
        self.assertNotIn('user_confirmation', schema.model_json_schema()['$defs']['SlotUpdates']['properties'])

    def test_query_does_not_require_null_slots_from_generation_or_editing(self):
        schema = self.schema()
        payload = {'routes': ['task'], 'commands': [
            {'command': 'start_flow', 'flow': 'network_query'},
            {'command': 'set_slots', 'slots': {'query_action': 'road_details', 'road_name': '人民路'}}]}
        plan = self.module.decision_to_plan(schema.model_validate(payload))
        self.assertEqual({'query_action': 'road_details', 'road_name': '人民路'}, plan.task.commands[1].slots)
        for update in ({'invented_slot': True}, {'edge_ids': 'east'}, {'query_action': 'invented_action'}, {}):
            with self.subTest(update=update), self.assertRaises(ValidationError):
                schema.model_validate({'routes': ['task'], 'commands': [
                    {'command': 'set_slots', 'slots': update}]})

    def test_traffic_query_operations_match_menu_and_skill(self):
        from typing import get_args
        from backend.skill_runtime.demand_models import DemandQuery
        from backend.task.flow.demand_policy import QUERY, FIELDS

        self.schema()
        schema = self.module.build_decision_schema(self.flows, target='traffic_query')
        operations = get_args(DemandQuery.model_fields['operation'].annotation)
        self.assertEqual(tuple(QUERY), operations)
        self.assertEqual(len(operations), 7)
        self.assertEqual(operations[0], 'vehicle_total')
        self.assertEqual(QUERY['vehicle_total'], '车辆总数')
        slot = schema.model_json_schema()['$defs']['SlotUpdates']['properties']['traffic_query_action']
        self.assertEqual(slot['anyOf'][0]['enum'], list(operations))
        for operation in operations:
            self.assertIn(operation, FIELDS)
            decision = schema.model_validate({'routes': ['task'], 'commands': [
                {'command': 'set_slots', 'slots': {'traffic_query_action': operation}}]})
            plan = self.module.decision_to_plan(decision)
            self.assertEqual(plan.task.commands[0].slots['traffic_query_action'], operation)
        with self.assertRaises(ValidationError):
            schema.model_validate({'routes': ['task'], 'commands': [
                {'command': 'set_slots', 'slots': {'traffic_query_action': 'summary'}}]})

    def test_cancel_and_resume_cannot_be_mixed_with_slot_updates(self):
        schema = self.schema()
        for control in ('cancel_flow', 'resume_flow'):
            with self.subTest(control=control), self.assertRaises(ValidationError):
                schema.model_validate({'routes': ['task'], 'commands': [
                    {'command': control, **({'flow': None} if control == 'resume_flow' else {})},
                    {'command': 'start_flow', 'flow': 'real_network_generation'}]})

    def test_multi_intent_and_uncertainty_preserve_clarification(self):
        schema = self.schema()
        both = schema.model_validate({'routes': ['task', 'chitchat'], 'commands': [
            {'command': 'start_flow', 'flow': 'real_network_generation'}]})
        plan = self.module.decision_to_plan(both)
        self.assertIsNotNone(plan.task)
        self.assertIsNotNone(plan.chitchat)
        unclear = self.module.decision_to_plan(schema.model_validate({'routes': [], 'commands': []}))
        self.assertIsNone(unclear.task)
        self.assertIsNone(unclear.chitchat)

    def test_generic_json_slot_retains_nested_data(self):
        from backend.task.flow.flows import Flow, FlowSlot, FlowsList
        self.schema()
        schema = self.module.build_decision_schema(FlowsList(flows=[Flow('custom', slots=[FlowSlot('options')])]))
        nested = {'coordinates': [[0, 1], [2, 3]], 'flags': {'enabled': False}}
        decision = schema.model_validate({'routes': ['task'], 'commands': [
            {'command': 'start_flow', 'flow': 'custom'}, {'command': 'set_slots', 'slots': {'options': nested}}]})
        self.assertEqual(nested, self.module.decision_to_plan(decision).task.commands[1].slots['options'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
