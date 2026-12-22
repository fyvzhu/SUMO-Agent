"""Build the parameter schema for the selected operation.

Pydantic provides the input schema for the update_task tool.
Only the selected operation contributes model-writable fields.
"""

import json
import re
from typing import Annotated, Literal
from pydantic import AfterValidator, BeforeValidator, PlainSerializer
from backend.skill_runtime.edit_models import ConnectionEdit, NewEdge

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    create_model,
)

from backend.skill_runtime.fields import FIELDS
from backend.skill_runtime.registry import task_spec


class StrictPayload(BaseModel):
    model_config = ConfigDict(extra='forbid')


def _numeric(value):
    if isinstance(value, str) and re.fullmatch(r'-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?', value.strip()):
        return json.loads(value.strip())
    return value


def _partial(model):
    """Expose the execution contract, permitting partial input across turns."""
    return create_model(
        model.__name__ + 'Input', __base__=StrictPayload,
        **{key: (info.rebuild_annotation() | None, None)
           for key, info in model.model_fields.items()},
    )


def _encode_slot(value):
    # The durable slot stores JSON, the tool receives native typed objects.
    rows = value if isinstance(value, list) else [value]
    data = [row.model_dump(exclude_none=True) for row in rows]
    return json.dumps(data if isinstance(value, list) else data[0], ensure_ascii=False)


def _require_input(row):
    if not row.model_dump(exclude_none=True):
        raise ValueError("empty_edit")
    return row


_NONEMPTY = AfterValidator(_require_input)
_ENCODE = PlainSerializer(_encode_slot, return_type=str)
_CONNECTIONS = Annotated[list[Annotated[_partial(ConnectionEdit), _NONEMPTY]], Field(min_length=1), _ENCODE]
_NEW_EDGE = Annotated[_partial(NewEdge), _NONEMPTY, _ENCODE]


def slot_schema(target, *, exclude=(), include=None):
    from backend.skill_runtime.demand_models import VehicleShare
    number = Annotated[StrictInt | StrictFloat, BeforeValidator(_numeric)]
    types = {
        'vehicle_share': VehicleShare,
        'connections': _CONNECTIONS,
        'new_edge': _NEW_EDGE,
        'text': StrictStr,
        'number': number,
        'boolean': StrictBool,
        'list': list[JsonValue],
        'any': JsonValue,
    }
    fields = {
        name: (
            (
                Literal[tuple(slot.get("choices"))]
                if slot.get("choices")
                else (
                    list[types.get(slot.get("item_type"), JsonValue)]
                    if slot.get("type") == 'list' and slot.get("item_type")
                    else types.get(slot.get("type"), types['any'])
                )
            )
            | None,
            Field(default=None, description=(slot.get("description") or slot.get("label") or name) + '；用户未提供则 null'),
        )
        for name in sorted(task_spec(target).input_slots)
        if name not in exclude and (include is None or name in include)
        for slot in [FIELDS[name]] if not slot.get("read_only")
    }
    return create_model('SlotUpdates', __base__=StrictPayload, **fields)
