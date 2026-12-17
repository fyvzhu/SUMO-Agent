"""Vehicle-specific directed turns, physical ends and reachability diagnostics."""
from __future__ import annotations

import random
from collections import defaultdict

EXHAUSTIVE_LIMIT = 256
PROBE_SEED = 42
MAX_PROBES = 24


def permits(element, kind):
    allow = element.get('allow', '').split()
    deny = element.get('disallow', '').split()
    return (not allow or 'all' in allow or kind in allow) and 'all' not in deny and kind not in deny


def external_edges(root):
    return {e.get('id'): e for e in root.findall('edge')
            if e.get('function') != 'internal' and not e.get('id', '').startswith(':')}


def lanes(edge):
    return {int(lane.get('index', i)): lane for i, lane in enumerate(edge.findall('lane'))}


def lane_pair(connection, edges):
    try:
        source, target = edges[connection.get('from')], edges[connection.get('to')]
        if source.get('to') != target.get('from'):
            return None
        a, b = int(connection.get('fromLane')), int(connection.get('toLane'))
        if a < 0 or b < 0:
            return None
        return lanes(source)[a], lanes(target)[b]
    except (KeyError, TypeError, ValueError):
        return None


def turn_graph(root, edges, kind):
    """Use actual permitted connections, never infer a turn from touching nodes."""
    usable = {key: lanes(e) for key, e in edges.items()
              if any(permits(lane, kind) for lane in e.findall('lane'))}
    graph = {e: set() for e in usable}
    for c in root.iterfind('connection'):
        a, b = c.get('from'), c.get('to')
        if a not in usable or b not in usable or edges[a].get('to') != edges[b].get('from'):
            continue
        try:
            src, dst = usable[a][int(c.get('fromLane'))], usable[b][int(c.get('toLane'))]
        except (KeyError, TypeError, ValueError):
            continue
        if permits(src, kind) and permits(dst, kind) and permits(c, kind):
            graph[a].add(b)
    return graph


def reverse_graph(graph):
    reverse = {a: set() for a in graph}
    for a, targets in graph.items():
        for b in targets:
            reverse[b].add(a)
    return reverse


def reachable(graph, starts):
    seen = set(starts)
    stack = list(seen)
    while stack:
        for b in graph[stack.pop()]:
            if b not in seen:
                seen.add(b)
                stack.append(b)
    return seen


def weak_components(graph, reverse=None):
    reverse = reverse if reverse is not None else reverse_graph(graph)
    unseen, groups = set(graph), []
    for start in graph:
        if start not in unseen:
            continue
        stack, found = [start], {start}
        unseen.remove(start)
        while stack:
            a = stack.pop()
            for b in (graph[a] | reverse[a]) & unseen:
                unseen.remove(b)
                found.add(b)
                stack.append(b)
        groups.append(found)
    return sorted(groups, key=lambda group: (-len(group), min(group)))


def strong_components(graph, reverse):
    """Iterative Kosaraju avoids recursion depth limits on city networks."""
    seen, order = set(), []
    for start in graph:
        if start in seen:
            continue
        pending = [(start, False)]
        while pending:
            node, done = pending.pop()
            if done:
                order.append(node)
            elif node not in seen:
                seen.add(node)
                pending.append((node, True))
                pending.extend((n, False) for n in sorted(graph[node]) if n not in seen)
    seen, sizes, rank = set(), [], {}
    for start in reversed(order):
        if start in seen:
            continue
        pending, count = [start], 0
        while pending:
            node = pending.pop()
            if node in seen:
                continue
            seen.add(node)
            rank[node] = len(sizes)
            count += 1
            pending.extend(reverse[node] - seen)
        sizes.append(count)
    return sorted(sizes, reverse=True), rank


def physical_ends(endpoints, explicit):
    """Find physical terminals before applying any vehicle restrictions."""
    neighbours = defaultdict(set)
    for a, b in endpoints:
        neighbours[a].add(b)
        neighbours[b].add(a)
    return {n for n, links in neighbours.items() if len(links) == 1} | set(explicit)


def demand_boundaries(net, kind):
    """Require both a physical terminal and SUMO fringe status for random trips.

    SUMO accepts a terminal with just a U-turn as fringe. Such an edge remains
    traversable in the routing graph, so it is legal there as an interior edge.
    """
    edges = net.getEdges()
    fringe = physical_ends(((e.getFromNode(), e.getToNode()) for e in edges),
                           (n for n in net.getNodes() if n.getFringe() in ('outer', 'inner')))
    entries, exits = set(), set()
    for edge in edges:
        if not edge.allows(kind):
            continue
        if edge.getFromNode() in fringe and edge.is_fringe(edge.getIncoming()) and edge.getAllowedOutgoing(kind):
            entries.add(edge.getID())
        if edge.getToNode() in fringe and edge.is_fringe(edge.getOutgoing()) and any(
            edge in prev.getAllowedOutgoing(kind) for prev in edge.getIncoming()
        ):
            exits.add(edge.getID())
    return entries, exits


class RoadTopology:
    def __init__(self, root, kind):
        edges = external_edges(root)
        self.graph = turn_graph(root, edges, kind)
        self.reverse = reverse_graph(self.graph)
        self.sizes, self.rank = strong_components(self.graph, self.reverse)
        fringe = physical_ends(((e.get('from'), e.get('to')) for e in edges.values()),
                               (n.get('id') for n in root.iterfind('junction') if n.get('fringe') in ('outer', 'inner')))
        self.starts = {e for e, targets in self.graph.items() if targets}
        self.ends = {e for e, sources in self.reverse.items() if sources}
        self.entries = {e for e in self.starts - self.ends if edges[e].get('from') in fringe}
        self.exits = {e for e in self.ends - self.starts if edges[e].get('to') in fringe}
        self.interior = self.starts & self.ends
        self.unexpected = self.graph.keys() - self.entries - self.exits - self.interior
        self.starts -= self.unexpected
        self.ends -= self.unexpected
        self.small = len(self.graph) <= EXHAUSTIVE_LIMIT

    def diagnostics(self):
        weak = weak_components(self.graph, self.reverse)
        sizes = self.sizes
        # A vertex without predecessors or successors is a singleton SCC.
        core_count = len(sizes) - (len(self.graph) - len(self.interior))
        missing = set()
        if self.entries or self.exits:
            reached = reachable(self.graph, self.entries)
            served = reachable(self.reverse, self.exits)
            missing = self.graph.keys() - (reached & served)
        issues = self.unexpected | missing
        ok = len(weak) == 1 and not issues and (bool(self.entries) or core_count == 1)
        counts = dict(status='pass' if ok else 'review_required',
                      weak_components=len(weak), strong_components=len(sizes),
                      largest_weak_fraction=len(weak[0])/len(self.graph),
                      largest_strong_fraction=sizes[0]/len(self.graph),
                      core_components=core_count, entries=len(self.entries), exits=len(self.exits),
                      interior=len(self.interior), unexpected_count=len(self.unexpected),
                      unexpected_endpoints=sorted(self.unexpected)[:10],
                      off_corridor=len(missing), affected_edges=sorted(issues)[:10])
        if self.small and self.entries and self.exits:
            counts['boundary_pairs'] = len(self.entries) * len(self.exits)
            counts['boundary_reachable'] = sum(len(reachable(self.graph, [a]) & self.exits)
                                               for a in self.entries)
        return counts

    def sample(self, budget, focus=()):
        """Stratify by endpoint role. Bound work even if a stratum is tiny."""
        rng = random.Random(PROBE_SEED)
        pairs = {}

        def draw(origins, destinations, category, quota):
            if not origins or not destinations or quota <= 0:
                return
            left, right = sorted(origins), sorted(destinations)
            size = len(left) * len(right)
            for index in rng.sample(range(size), min(size, 4 * budget + 4)):
                a, b = left[index // len(right)], right[index % len(right)]
                # Orient interior samples downstream on one-way corridors. This
                # is a necessary direction check, not a pre-test of reachability.
                if a in self.interior and b in self.interior and self.rank[a] > self.rank[b]:
                    a, b = b, a
                if a == b or (a, b) in pairs:
                    continue
                pairs[a, b] = category
                quota -= 1
                if not quota or len(pairs) >= budget:
                    break

        focus = set(focus)
        unit = max(1, budget // 6)
        if focus:
            draw(focus & self.starts, self.ends, 'target', min(unit, budget))
            if len(pairs) < budget:
                draw(self.starts, focus & self.ends, 'target', unit - len(pairs))
        for origins, destinations, label, weight in (
            (self.entries, self.exits, 'entry_exit', 2),
            (self.entries, self.interior, 'entry_internal', 1),
            (self.interior, self.exits, 'internal_exit', 1),
            (self.interior, self.interior, 'internal', 1),
            (self.starts, self.ends, 'additional', budget),
        ):
            draw(origins, destinations, label, min(weight * unit, budget - len(pairs)))
        return pairs


def edit_targets(plan, before):
    selected = set(plan.get('edge_ids', ())) | set(plan.get('added_edge_ids', ()))
    for c in plan.get('connections', ()):
        selected.update((c['from_edge'], c['to_edge']))
    removed = set(plan.get('removed_edge_ids', ()))
    for e in removed:
        selected.update(before.graph.get(e, ()))
        selected.update(before.reverse.get(e, ()))
    return selected - removed


def compare_edit(before, after, plan, pairs):
    """Compare identical OD on both graphs; audit every dropped movement even on large nets."""
    old, new = before.graph, after.graph
    removed = set(plan.get('removed_edge_ids', ())) if plan['operation'] in ('crop', 'delete_edges', 'set_oneway') else set()
    permission = set(plan['edge_ids']) if plan['operation'] == 'set_permissions' else set()
    deleted = {(c['from_edge'], c['to_edge']) for c in plan.get('connections', ()) if c['action'] == 'delete'}
    unexpected = old.keys() - new.keys() - removed - permission
    lost_turns = []
    expected = {}
    for a, targets in old.items():
        if a in removed:
            continue
        expected[a] = targets - removed
        for b in targets - new.get(a, set()) - removed:
            if a in permission or b in permission or (a, b) in deleted:
                expected[a].discard(b)
            else:
                lost_turns.append((a, b))
    # Keep baseline pairs even when they can no longer be sampled on the edited network.
    exhaustive = before.small and after.small
    if exhaustive:
        inventory = old.keys() | new.keys()
        selected = {a: inventory - {a} for a in inventory}
    else:
        selected = defaultdict(set)
        for a, b in pairs:
            selected[a].add(b)

    def routes(graph, a, destinations):
        return reachable(graph, [a]) & destinations if a in graph else set()

    total_before = total_after = lost = unintended = 0
    examples = []
    for a, destinations in selected.items():
        prior = routes(old, a, destinations)
        current = routes(new, a, destinations)
        total_before += len(prior)
        total_after += len(current)
        if prior - current:
            lost += len(prior - current)
            extra = (prior - current) & routes(expected, a, destinations)
            unintended += len(extra)
            if len(examples) < 8:
                examples.extend((a, b) for b in sorted(extra)[:8-len(examples)])
    return dict(status='review_required' if unintended or unexpected or lost_turns else 'pass',
                exhaustive=exhaustive, compared=sum(map(len, selected.values())),
                before=total_before, after=total_after, lost=lost, unexpected_lost=unintended,
                unexpected_turns=len(lost_turns), unexpected_removed=len(unexpected),
                examples=examples, turn_examples=lost_turns[:8])
