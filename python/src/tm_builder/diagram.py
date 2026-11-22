"""Generate state diagrams directly from validated machine definitions.

Positions come from ``tm_builder.layout``; Graphviz only draws them (``layout=nop2``
reads node positions, cluster boxes and edge splines from the DOT file).
"""

from collections import defaultdict
from html import escape as html_escape

from graphviz import Digraph, escape

from tm_builder.definition import MachineDefinition
from tm_builder.layout import ARROW, Layout, Spec, build_layout, text_width

LINE = "#64748b"
TAG_FILL = "#f4f5fb"
TAG_SIZE = 10
CORNER = 5.0


def rule_lines(definition: MachineDefinition, rules) -> list[str]:
    """Compact text for the rules of one connection; idle tapes are left out."""
    lines = []
    for rule in rules:
        parts = []
        for index, (read, write, move) in enumerate(rule.tapes):
            if definition.tapes > 1 and read == write == definition.blank and move == "S":
                continue
            text = f"{read} → {write}, {move}"
            parts.append(f"{index + 1}: {text}" if definition.tapes > 1 else text)
        lines.append("  ".join(parts) or "idle")
    return lines


def machine_diagram(definition: MachineDefinition, labels: str = "auto") -> Digraph:
    """Build the DOT graph. ``labels`` is ``"numbers"``, ``"text"`` or ``"auto"``."""
    grouped = defaultdict(list)
    for t in definition.transitions:
        grouped[t.source, t.to].append(t)
    pairs = list(grouped)
    lines = {pair: rule_lines(definition, rules) for pair, rules in grouped.items()}
    if labels == "auto":
        small = sum(len(v) for v in lines.values()) <= 36 and definition.tapes <= 3
        labels = "text" if small else "numbers"
    numbers = labels == "numbers"
    tag_size = {}
    tag_html = {}
    for n, pair in enumerate(pairs, 1):
        if numbers:
            text = str(n)
            w, h = max(17.0, text_width(text, TAG_SIZE) + 9), 14.0
            tag_html[pair] = f'<TABLE BORDER="0" CELLBORDER="1" CELLSPACING="0" CELLPADDING="0" BGCOLOR="{TAG_FILL}" COLOR="{LINE}"><TR><TD WIDTH="{w:.0f}" HEIGHT="{h:.0f}" FIXEDSIZE="TRUE"><FONT POINT-SIZE="{TAG_SIZE}">{text}</FONT></TD></TR></TABLE>'
        else:
            w = max(text_width(line, 11) for line in lines[pair]) + 10
            h = len(lines[pair]) * 14.0 + 4
            rows = "".join(f'<TR><TD ALIGN="LEFT" BALIGN="LEFT" WIDTH="{w:.0f}" HEIGHT="14" FIXEDSIZE="TRUE"><FONT POINT-SIZE="11">{html_escape(line)}</FONT></TD></TR>'
                           for line in lines[pair])
            tag_html[pair] = f'<TABLE BORDER="0" CELLBORDER="0" CELLSPACING="0" CELLPADDING="0" BGCOLOR="{TAG_FILL}">{rows}</TABLE>'
        tag_size[pair] = (w, h)

    spec = Spec(states=list(definition.states), start=definition.start, accept=set(definition.accept),
                groups=[(name, list(members)) for name, members in definition.groups.items()],
                edges=pairs, tag_size=tag_size, tag_beside=not numbers)
    layout = build_layout(spec)
    return _emit(definition, layout, pairs, tag_html, grouped)


def _flip(point, height):
    return f"{point[0]:.2f},{height - point[1]:.2f}"


def _bezier(points, height, arrow=True):
    """Orthogonal polyline to a Graphviz spline with rounded corners and a trailing arrowhead."""
    pts = list(points)
    tip = pts[-1]
    if arrow and len(pts) >= 2:
        px, py = pts[-2]
        length = ((tip[0] - px) ** 2 + (tip[1] - py) ** 2) ** 0.5 or 1.0
        pts[-1] = (tip[0] - (tip[0] - px) / length * ARROW, tip[1] - (tip[1] - py) / length * ARROW)
    out = [pts[0]]
    cur = pts[0]

    def line(to):
        nonlocal cur
        out.extend([(cur[0] + (to[0] - cur[0]) / 3, cur[1] + (to[1] - cur[1]) / 3),
                    (cur[0] + 2 * (to[0] - cur[0]) / 3, cur[1] + 2 * (to[1] - cur[1]) / 3), to])
        cur = to

    def unit(a, b):
        d = ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 or 1.0
        return (b[0] - a[0]) / d, (b[1] - a[1]) / d, d

    for k in range(1, len(pts) - 1):
        a, b, c = pts[k - 1], pts[k], pts[k + 1]
        ux, uy, d1 = unit(a, b)
        vx, vy, d2 = unit(b, c)
        r = min(CORNER, d1 / 2, d2 / 2)
        enter, leave = (b[0] - ux * r, b[1] - uy * r), (b[0] + vx * r, b[1] + vy * r)
        line(enter)
        out.extend([(enter[0] + (b[0] - enter[0]) * 0.55, enter[1] + (b[1] - enter[1]) * 0.55),
                    (leave[0] + (b[0] - leave[0]) * 0.55, leave[1] + (b[1] - leave[1]) * 0.55), leave])
        cur = leave
    line(pts[-1])
    body = " ".join(_flip(p, height) for p in out)
    return f"e,{_flip(tip, height)} {body}" if arrow else body


def _emit(definition, layout: Layout, pairs, tag_html, grouped) -> Digraph:
    height = layout.height
    graph = Digraph("machine")
    graph.attr(layout="nop2", bgcolor="transparent", pad="0.1", bb=f"0,0,{layout.width:.2f},{height:.2f}")
    graph.attr("node", shape="circle", fontname="Helvetica", color=LINE, fixedsize="true")
    graph.attr("edge", fontname="Helvetica", fontsize=str(TAG_SIZE), color=LINE, arrowsize="0.7")
    identifiers = {state: f"state_{i}" for i, state in enumerate(definition.states)}
    members_of = {}

    def add_state(target, state):
        x, y, r = layout.nodes[state]
        target.node(identifiers[state], label=escape(state), id=identifiers[state], pos=_flip((x, y), height),
                    width=f"{2 * r / 72:.3f}", height=f"{2 * r / 72:.3f}",
                    shape="doublecircle" if state in definition.accept else "circle",
                    color="#d14c49" if state in definition.reject else LINE)

    grouped_states = set()
    for index, (name, x0, y0, x1, y1, centre, label_lines) in enumerate(layout.boxes):
        members = definition.groups[name]
        with graph.subgraph(name=f"cluster_{index}") as cluster:
            label = "<" + "<BR/>".join(html_escape(line) for line in label_lines) + ">"
            cluster.attr(label=label, id=f"group_{index}", labelloc="t",
                         bb=f"{x0:.2f},{height - y1:.2f},{x1:.2f},{height - y0:.2f}", lp=_flip(centre, height),
                         style="rounded,filled", color="#8b93b8", fillcolor="#e4e7f4",
                         fontname="Helvetica", fontsize="13", fontcolor="#202236", penwidth="1.6")
            for state in members:
                add_state(cluster, state)
                grouped_states.add(state)
    for state in definition.states:
        if state not in grouped_states:
            add_state(graph, state)

    start_id = "start_arrow"
    if layout.start:
        graph.node(start_id, shape="point", label="", width="0.04", height="0.04", pos=_flip(layout.start[0], height))
        graph.edge(start_id, identifiers[definition.start], pos=_bezier(layout.start, height))
    for n, pair in enumerate(pairs):
        source, target = pair
        if source == target:
            points = layout.loops[source]
            path = f"e,{_flip(points[-1], height)} " + " ".join(_flip(p, height) for p in points[:-1])
        else:
            path = _bezier(layout.wires[pair], height)
        graph.edge(identifiers[source], identifiers[target], label="<" + tag_html[pair] + ">",
                   lp=_flip(layout.tags[pair], height), pos=path,
                   id=f"edge_{definition.states.index(source)}_{definition.states.index(target)}")
    return graph
