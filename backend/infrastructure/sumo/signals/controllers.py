"""Selection from one remote catalog. Numbers only refer to a published menu."""
import re
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

SEEDS = tuple(range(1000, 2000, 100))
AlgorithmId = Annotated[str, StringConstraints(pattern=r'^[a-z][a-z0-9_]{0,47}$')]


class Algorithm(BaseModel):
    id: AlgorithmId
    name: str = Field(min_length=1, max_length=60, pattern=r'^[\p{L}\p{N} ._()+（）-]+$')
    kind: Literal['rule', 'rl']
    enabled: bool = Field(default=True, strict=True)

    @property
    def label(self):
        return f'{self.name}（{"规则" if self.kind == "rule" else "强化学习"}，{self.id}）'


def user_selection(task, text, values):
    from backend.domain.interaction import numbered_choices
    visible = numbered_choices(task.interaction)
    if task.interaction.get('slot') == 'strategies' and visible:
        if re.fullmatch(r'(?:选择?|比较|对比)?[\d\s、第种号,，和与及+＋。]+', text):
            numbers = [int(n) for n in re.findall(r'\d+', text)]
            if not numbers or any(n not in visible for n in numbers):
                raise ValueError('option_not_shown')
            return [visible[n]['updates']['strategies'][0] for n in numbers]
        if values == ['all'] and re.search('全部|所有|全选|都[选跑做比]', text):
            return [item['updates']['strategies'][0] for item in visible.values()]
    if values in (['all'], ['recommend']) and not re.search(
            '全部|所有|全选|都[选跑做比]|推荐|你选|你来|你决定|自行|默认策略', text+' '+task.objective):
        return []
    return values


def resolve(values, catalog):
    if values == ['all']:
        return list(catalog)
    if values == ['recommend']:
        return sorted(catalog, key=lambda k: k != 'fixed_time')[:2]

    def normalized(value):
        return re.sub(r'[-_ ]', '', value).casefold()

    aliases = {'固定配时': 'fixed_time', '固定配时控制': 'fixed_time',
               '最大压力': 'max_pressure', '最大压力控制': 'max_pressure', '贪心': 'greedy'}
    result = []
    for value in values:
        if value in catalog:
            result.append(value)
            continue
        matches = [item.id for item in catalog.values()
                   if normalized(value) in (normalized(item.id), normalized(item.name))
                   or aliases.get(value) == item.id]
        if len(matches) != 1:
            raise ValueError('所选算法当前不可用或名称不明确，请按最新菜单选择。')
        result.append(matches[0])
    return list(dict.fromkeys(result))
