"""Modules of a machine: user groups plus automatic sections for states left ungrouped.

Big machines often have a few named groups and one large main flow outside them.
The viewer and exports treat that flow as consecutive *sections*, cut where the
fewest transitions cross, so every part of the diagram is a module that can be
collapsed or expanded. Sections are a view only: they never change the YAML.
"""

from __future__ import annotations

from dataclasses import dataclass

from tm_builder.definition import MachineDefinition

AUTO_MIN = 30        # ungrouped states needed before sections are created
SECTION_MIN = 8
SECTION_MAX = 22
SECTION_GOAL = 14


@dataclass
class Module:
    name: str
    members: list[str]
    auto: bool = False


def effective_modules(definition: MachineDefinition) -> list[Module]:
    modules = [Module(name, list(members)) for name, members in definition.groups.items()]
    grouped = {s for m in modules for s in m.members}
    loose = [s for s in definition.states if s not in grouped]
    if len(loose) > AUTO_MIN:
        taken = {m.name for m in modules}
        for number, members in enumerate(cluster_sections(definition, loose), 1):
            name = f"Section {number}"
            while name in taken:
                name += "'"
            taken.add(name)
            modules.append(Module(name, members, auto=True))
    return modules


def _flow_order(definition: MachineDefinition, loose: list[str]) -> list[str]:
    inside = set(loose)
    following: dict[str, list[str]] = {s: [] for s in loose}
    for t in definition.transitions:
        if t.source in inside and t.to in inside and t.to != t.source and t.to not in following[t.source]:
            following[t.source].append(t.to)
    order, seen = [], set()
    roots = ([definition.start] if definition.start in inside else []) + loose
    for root in roots:
        if root in seen:
            continue
        stack = [root]
        while stack:
            state = stack.pop()
            if state in seen:
                continue
            seen.add(state)
            order.append(state)
            stack.extend(reversed([t for t in following[state] if t not in seen]))
    return order


def cluster_sections(definition: MachineDefinition, loose: list[str]) -> list[list[str]]:
    """Cut the flow order into sections with few transitions crossing the cuts."""
    order = _flow_order(definition, loose)
    n = len(order)
    position = {s: i for i, s in enumerate(order)}
    spans = [0] * (n + 1)          # spans[j]: transitions crossing the cut before position j
    seen = set()
    for t in definition.transitions:
        a, b = position.get(t.source), position.get(t.to)
        if a is None or b is None or a == b or (t.source, t.to) in seen:
            continue
        seen.add((t.source, t.to))
        for j in range(min(a, b) + 1, max(a, b) + 1):
            spans[j] += 1
    inf = float("inf")
    best = [inf] * (n + 1)
    cut = [0] * (n + 1)
    best[0] = 0.0
    for j in range(1, n + 1):
        for i in range(max(0, j - SECTION_MAX), j):
            size = j - i
            if best[i] == inf or (size < SECTION_MIN and j != n):
                continue
            cost = best[i] + (spans[i] if i else 0) + 0.25 * abs(size - SECTION_GOAL)
            if j == n and size < SECTION_MIN:
                cost += 2 * (SECTION_MIN - size)
            if cost < best[j]:
                best[j], cut[j] = cost, i
    sections, j = [], n
    while j > 0:
        sections.append(order[cut[j]:j])
        j = cut[j]
    return sections[::-1]
