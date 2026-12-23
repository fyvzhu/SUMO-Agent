"""SUMO native programs and SimSkill-style lane pressure control."""
from dataclasses import dataclass
import re


def greens(state):
    return bool(set(state) & set('Gg')) and not set(state) & set('Yy')


def program(logic, actuated):
    # Only override the controller. Leave geometry, links and demand untouched.
    logic.set('programID', 'experiment-' + logic.get('programID'))
    logic.set('type', 'actuated' if actuated else 'static')
    for p in logic.findall('phase'):
        if actuated and greens(p.get('state')):
            p.attrib.setdefault('minDur', '10')
            p.attrib.setdefault('maxDur', '60')
        else:
            for attr in ['minDur', 'maxDur', 'earliestEnd', 'latestEnd']:
                p.attrib.pop(attr, None)
    return logic


class Pressure:
    """One independent state machine per intersection. Hold via online TraCI states."""
    min_green = 10
    interval = 5
    clearance_cap = 12

    def __init__(self, tls, junction, phases, links, begin):
        self.tls = tls
        self.id = junction
        self.phases = phases
        self.moves = {}
        for i, phase in enumerate(phases):
            if greens(phase.state):
                served = [link for flag, group in zip(phase.state, links)
                          if flag in 'gG' for link in group]
                self.moves[i] = tuple({link[k] for link in served if link[k]} for k in range(3))
        self.current = next(iter(self.moves), None)
        self.enabled = len(self.moves) > 1
        if self.enabled:
            self.enter(self.current, begin)

    def show(self, state):
        self.tls.setRedYellowGreenState(self.id, state)

    def enter(self, index, now):
        self.show(self.phases[index].state)
        self.current = index
        self.stage = 'green'
        self.until = now + self.min_green

    def step(self, now, queues, occupancy):
        if now < self.until:
            return
        if self.stage == 'yellow':
            self.show('r' * len(self.phases[self.current].state))
            self.stage = 'clear'
            self.until = now + self.red
            self.cap = now + self.clearance_cap
            return
        if self.stage == 'clear':
            if now >= self.cap or not any(occupancy[l] for l in self.moves[self.current][2]):
                self.enter(self.target, now)
            return
        self.until = now + self.interval
        scores = {i: sum(queues[l] for l in up) - sum(queues[l] for l in down)
                  for i, (up, down, _) in self.moves.items()}
        self.target = max(scores, key=scores.get)
        if scores[self.target] <= scores[self.current]:
            return
        # A different target may cut off greens that the original yellow kept open.
        source = self.phases[self.current].state
        following = self.phases[(self.current + 1) % len(self.phases)]
        has_yellow = bool(set(following.state) & set('Yy'))
        after = self.phases[(self.current + 1 + int(has_yellow)) % len(self.phases)]
        self.red = after.duration if set(after.state) <= set('Rr') else 1
        self.show(''.join('y' if c in 'gG' else 'r' for c in source))
        self.stage = 'yellow'
        self.until = now + (following.duration if has_yellow else 3)


@dataclass(frozen=True)
class Controller:
    label: str
    actuated: bool = False
    driver: type | None = None
    version: str = '1.0'


REGISTRY = {
    'fixed_time': Controller('Fixed-Time'),
    'actuated': Controller('Actuated', actuated=True),
    'max_pressure': Controller('Max-Pressure', driver=Pressure),
}


def user_selection(task, text, values):
    """Resolve numeric replies against the exact menu shown in this session."""
    from backend.domain.interaction import numbered_choices
    visible = numbered_choices(task.interaction)
    if task.interaction.get('slot')=='strategies' and visible and re.fullmatch(
            r'[\d\s、,，和与及+＋]+', text):
        numbers = [int(n) for n in re.findall(r'\d+',text)]
        if not numbers or any(n not in visible for n in numbers):
            raise ValueError('option_not_shown')
        return [visible[n]['updates']['strategies'][0] for n in numbers]
    if not task.slots.get('strategies') and not re.search(
            r'全部|所有|全选|都[选跑做比]|三种|推荐|你选|你来|你决定|自行|默认策略|定时|定周期|定配时|固定|感应|压力|'
            r'\d+\s*[、,，和与及+＋]\s*\d+|'+ '|'.join(re.escape(k).replace('_','[-_ ]?') for k in REGISTRY),
            text+' '+task.objective,re.I):
        return []
    return values


def controllers(values):
    aliases = {str(i): k for i, k in enumerate(REGISTRY, 1)}
    ids = [aliases.get(v, v.lower().replace('-', '_')) for v in values]
    if ids == ['all']:
        return list(REGISTRY)
    if ids == ['recommend']:
        return ['fixed_time', 'actuated']
    if not set(ids) <= REGISTRY.keys() or len(set(ids)) < 2:
        raise ValueError('请选择至少两种不同的可用信号控制策略')
    return list(dict.fromkeys(ids))
