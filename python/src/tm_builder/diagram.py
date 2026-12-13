"""Generate state diagrams directly from validated machine definitions.

Positions come from ``tm_builder.layout``; Graphviz only draws them (``layout=nop2``
reads node positions, cluster boxes and edge splines from the DOT file).
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from html import escape as html_escape

from graphviz import Digraph, escape

from tm_builder.definition import MachineDefinition
from tm_builder.layout import ARROW, NODE_R, Layout, Shape, Spec, build_layout, route, text_width
from tm_builder.modules import Module, effective_modules

LINE = "#64748b"
TAG_FILL = "#f4f5fb"
# Neighbouring connections cycle through these (colour, line style) so wires running side by side can be told apart.
EDGE_STYLES = (
    (LINE, "solid"), ("#2563eb", "dashed"), ("#c2410c", "solid"), ("#0f766e", "dashed"),
    ("#7c3aed", "solid"), ("#b45309", "dashed"), ("#be185d", "solid"), ("#4d7c0f", "dashed"),
)
TAG_SIZE = 10
TEXT_SIZE = 8      # transition texts
TEXT_LINE = 10.0   # their line height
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
        lines.append("  |  ".join(parts) or "idle")
    return lines


def _connections(definition: MachineDefinition, labels: str = "auto"):
    grouped = defaultdict(list)
    for t in definition.transitions:
        grouped[t.source, t.to].append(t)
    lines = {pair: rule_lines(definition, rules) for pair, rules in grouped.items()}
    if labels == "auto":
        labels = "text"      # the transitions themselves, whatever their number; the layout spaces the diagram for them
    return grouped, lines, labels == "numbers"


def edge_legend(definition: MachineDefinition) -> dict:
    """Numbered connections shown by the diagram; empty entries when labels are written out."""
    grouped, lines, numbers = _connections(definition)
    states = definition.states
    entries = [{"number": n, "from": source, "to": target, "rules": lines[source, target],
                "id": f"edge_{states.index(source)}_{states.index(target)}"}
               for n, (source, target) in enumerate(grouped, 1)] if numbers else []
    return {"numbered": numbers, "entries": entries}


# ------------------------------------------------------------------------ module views


@dataclass
class View:
    """What one diagram shows: states and collapsed modules as nodes, and the links between them."""
    modules: list[Module]
    keys: list[str]                                     # node keys: state names or "module:<name>"
    links: dict[tuple[str, str], list[tuple[str, str]]]  # node pair -> underlying state pairs
    expanded: list[tuple[int, Module]]                  # modules drawn as boxes, with their index
    start: str | None
    numbered_forced: bool


def _module_key(name: str) -> str:
    return "module:" + name


def build_view(definition: MachineDefinition, collapsed: Iterable[str] = (), focus: str | None = None) -> View:
    modules = effective_modules(definition)
    by_name = {m.name: (i, m) for i, m in enumerate(modules)}
    if focus is not None and focus not in by_name:
        raise ValueError(f"Unknown module: {focus}")
    shut = set(collapsed) & set(by_name)
    if focus is not None:
        shut = set(by_name) - {focus}
    module_of: dict[str, str] = {}
    for m in modules:
        for state in m.members:
            module_of.setdefault(state, m.name)

    def key(state: str) -> str:
        name = module_of.get(state)
        return _module_key(name) if name in shut else state

    links: dict[tuple[str, str], list[tuple[str, str]]] = {}
    seen_pairs = set()
    for t in definition.transitions:
        if (t.source, t.to) in seen_pairs:
            continue
        seen_pairs.add((t.source, t.to))
        a, b = key(t.source), key(t.to)
        if focus is not None and focus not in (module_of.get(t.source), module_of.get(t.to)):
            continue
        if a == b and a.startswith("module:"):
            continue
        links.setdefault((a, b), []).append((t.source, t.to))
    wanted: dict[str, None] = {}
    if focus is None:
        for state in definition.states:
            wanted[key(state)] = None
    else:
        for state in definition.states:
            if module_of.get(state) == focus:
                wanted[state] = None
        for a, b in links:
            wanted[a] = wanted[b] = None
    keys = list(wanted)
    start = key(definition.start) if definition.start and key(definition.start) in wanted else None
    expanded = [(i, m) for i, m in enumerate(modules) if m.name not in shut and (focus is None or m.name == focus)]
    forced = any(len(v) > 1 or k[0].startswith("module:") or k[1].startswith("module:") for k, v in links.items())
    return View(modules, keys, links, expanded, start, forced)


def module_names(definition: MachineDefinition) -> list[dict]:
    return [{"name": m.name, "states": len(m.members), "auto": m.auto, "index": i}
            for i, m in enumerate(effective_modules(definition))]


def _legend_table(entries, width: float):
    """HTML table with the numbered connections, in independent columns about as wide as the diagram."""
    font = 10
    sizes = []
    for n, source, target, rules in entries:
        head = f"{n}  {source} → {target}"
        w = max([text_width(head, font + 1) + 6] + [text_width(r, font) + 14 for r in rules]) + 22
        sizes.append((w, 13.0 * (1 + len(rules)) + 9))
    total_h = sum(h for _, h in sizes)

    def split(count):
        target, columns, current, acc = total_h / count, [], [], 0.0
        for k, (_, h) in enumerate(sizes):
            if current and acc + h / 2 > target and len(columns) < count - 1:
                columns.append(current)
                current, acc = [], 0.0
            current.append(k)
            acc += h
        return columns + [current]

    best = split(1)
    for count in range(1, len(entries) + 1):
        columns = split(count)
        if sum(max(sizes[k][0] for k in col) for col in columns) > width and count > 1:
            break
        best = columns
    outer = ['<TABLE BORDER="0" CELLBORDER="0" CELLSPACING="0" CELLPADDING="0"><TR>']
    total_w = height = 0.0
    for col in best:
        col_w = max(sizes[k][0] for k in col)
        total_w += col_w
        height = max(height, sum(sizes[k][1] for k in col))
        outer.append('<TD VALIGN="TOP"><TABLE BORDER="0" CELLBORDER="0" CELLSPACING="0" CELLPADDING="0">')
        for k in col:
            n, source, target, rules = entries[k]
            body = f"<B>{n}</B>  {html_escape(source)} → {html_escape(target)}"
            body += "".join(f'<BR ALIGN="LEFT"/>{html_escape(rule)}' for rule in rules)
            outer.append(f'<TR><TD ALIGN="LEFT" VALIGN="TOP" BALIGN="LEFT" WIDTH="{col_w:.0f}" HEIGHT="{sizes[k][1]:.0f}" '
                         f'FIXEDSIZE="TRUE"><FONT POINT-SIZE="{font}">{body}</FONT></TD></TR>')
        outer.append("</TABLE></TD>")
    outer.append("</TR></TABLE>")
    return "".join(outer), total_w, height


def _wrap(text: str, limit: float = 150.0) -> list[str]:
    lines, current = [], ""
    for word in text.split():
        trial = (current + " " + word).strip()
        if current and text_width(trial, 13) > limit:
            lines.append(current)
            current = word
        else:
            current = trial
    return (lines + [current])[:3]


def _link_text(view: View, definition: MachineDefinition, lines, pair, pairs_in) -> list[str]:
    if len(pairs_in) == 1 and not (pair[0].startswith("module:") or pair[1].startswith("module:")):
        return lines[pairs_in[0]]
    shown = [f"{a} → {b}" for a, b in pairs_in[:10]]
    return shown + ([f"+{len(pairs_in) - 10} more"] if len(pairs_in) > 10 else [])


def _link_name(key: str) -> str:
    return key[7:] if key.startswith("module:") else key


# Recent routings and layouts. Placing a large machine takes seconds, and most requests repeat one:
# the exported diagram, undo, or a rule edit that leaves the numbered connections alone.
_PLANS: dict = {}
_LAYOUTS: dict = {}
_SHAPES: dict = {}


def _remember(cache: dict, key, make, keep: int):
    value = cache.pop(key, None) or make()
    cache[key] = value
    while len(cache) > keep:
        cache.pop(next(iter(cache)), None)
    return value


def _spec_key(spec: Spec) -> tuple:
    return (tuple(spec.states), spec.start, tuple((name, tuple(members)) for name, members in spec.groups),
            tuple(spec.edges), tuple(spec.tag_size.items()), tuple(spec.size.items()), frozenset(spec.rect),
            spec.tag_beside)


def _plan(spec: Spec) -> tuple:
    return _remember(_PLANS, _spec_key(spec), lambda: route(spec), 8)


def _layout(spec: Spec, least: dict[str, Shape] | None = None) -> Layout:
    key = (build_layout, _spec_key(spec), tuple(sorted((least or {}).items())))
    layout = _remember(_LAYOUTS, key, lambda: build_layout(spec, least, _plan(spec)), 8)
    return replace(layout)  # a legend widens the returned copy only


def _natural(spec: Spec) -> dict[str, Shape]:
    """What each expanded module of a view needs by itself."""
    return _remember(_SHAPES, _spec_key(spec), lambda: build_layout(spec, None, _plan(spec)).modules, 64)


def _module_shapes(definition: MachineDefinition, labels: str, names: list[str]) -> dict[str, Shape]:
    """Inside sizes for the named modules that fit them both in the full diagram and in their own view, so a module
    looks the same in either."""
    full = _natural(_prepare(definition, labels, build_view(definition))[0])
    result = {}
    for name in names:
        own = _natural(_prepare(definition, labels, build_view(definition, focus=name))[0]).get(name)
        shape = full[name].merge(own) if name in full else own
        if shape is not None:
            result[name] = shape
    return result


def _prepare(definition: MachineDefinition, labels: str, view: View):
    """The layout input for a view, with the tag markup and captions used to draw it."""
    grouped, lines, numbers = _connections(definition, labels)
    numbers = numbers or view.numbered_forced
    pairs = list(view.links)
    texts = {pair: _link_text(view, definition, lines, pair, view.links[pair]) for pair in pairs}
    tag_size = {}
    tag_html = {}
    for n, pair in enumerate(pairs, 1):
        if numbers:
            text = str(n)
            w, h = max(17.0, text_width(text, TAG_SIZE) + 9), 14.0
            tag_html[pair] = f'<TABLE BORDER="0" CELLBORDER="1" CELLSPACING="0" CELLPADDING="0" BGCOLOR="{TAG_FILL}" COLOR="{LINE}"><TR><TD WIDTH="{w:.0f}" HEIGHT="{h:.0f}" FIXEDSIZE="TRUE"><FONT POINT-SIZE="{TAG_SIZE}">{text}</FONT></TD></TR></TABLE>'
        else:
            # One row per tape, so a multi-tape rule is narrow; a small gap separates the rules.
            rules = [line.split("  |  ") for line in texts[pair]]
            w = max(text_width(part, TEXT_SIZE) for rule in rules for part in rule) + 6
            gap = 3
            h = sum(len(rule) for rule in rules) * TEXT_LINE + gap * (len(rules) - 1) + 2
            spacer = f'<TR><TD WIDTH="{w:.0f}" HEIGHT="{gap}" FIXEDSIZE="TRUE"></TD></TR>'
            rows = spacer.join("".join(f'<TR><TD ALIGN="LEFT" BALIGN="LEFT" WIDTH="{w:.0f}" HEIGHT="{TEXT_LINE:.0f}" FIXEDSIZE="TRUE"><FONT POINT-SIZE="{TEXT_SIZE}">{html_escape(part)}</FONT></TD></TR>'
                                       for part in rule) for rule in rules)
            tag_html[pair] = f'<TABLE BORDER="0" CELLBORDER="0" CELLSPACING="0" CELLPADDING="0" BGCOLOR="{TAG_FILL}">{rows}</TABLE>'
        tag_size[pair] = (w, h)

    size, rect, captions = {}, set(), {}
    module_size = {m.name: len(m.members) for m in view.modules}
    for key in view.keys:
        if key.startswith("module:"):
            name = key[7:]
            captions[key] = _wrap(name)
            width = 1.12 * max(text_width(line, 13) for line in captions[key] + [f"{module_size[name]} states"])
            size[key] = (max(56.0, width / 2 + 16), 14.0 * (len(captions[key]) + 1) / 2 + 12)
            rect.add(key)
        else:
            r = NODE_R + (3 if key in definition.accept else 0)   # states have one fixed size; the label shrinks to fit
            size[key] = (r, r)
    known = set(view.keys)
    spec = Spec(states=view.keys, start=view.start,
                groups=[(m.name, [s for s in m.members if s in known]) for _, m in view.expanded],
                edges=pairs, tag_size=tag_size, size=size, rect=rect, tag_beside=not numbers)
    return spec, numbers, pairs, texts, tag_html, captions, module_size


def machine_diagram(definition: MachineDefinition, labels: str = "auto", legend: bool = False,
                    collapsed: Iterable[str] = (), focus: str | None = None) -> Digraph:
    """Build the DOT graph. ``labels`` is ``"numbers"``, ``"text"`` or ``"auto"``.

    ``legend`` appends a table explaining the numbered connections (for exported files).
    ``collapsed`` names modules drawn as one node; ``focus`` shows a single module with its neighbours.
    """
    view = build_view(definition, collapsed, focus)
    spec, numbers, pairs, texts, tag_html, captions, module_size = _prepare(definition, labels, view)
    names = [m.name for _, m in view.expanded]
    layout = _layout(spec, _module_shapes(definition, labels, names) if names else None)
    entries = []
    if numbers:
        entries = [(n, _link_name(a), _link_name(b), texts[a, b]) for n, (a, b) in enumerate(pairs, 1)]
    return _emit(definition, view, layout, pairs, tag_html, captions, module_size, entries if legend else [])


def view_legend(definition: MachineDefinition, collapsed: Iterable[str] = (), focus: str | None = None) -> dict:
    """Legend entries matching ``machine_diagram`` for the same view."""
    grouped, lines, numbers = _connections(definition)
    view = build_view(definition, collapsed, focus)
    if not (numbers or view.numbered_forced):
        return {"numbered": False, "entries": []}
    ids = {s: i for i, s in enumerate(definition.states)}
    entries = []
    for n, (pair, pairs_in) in enumerate(view.links.items(), 1):
        plain = not (pair[0].startswith("module:") or pair[1].startswith("module:"))
        entries.append({"number": n, "from": _link_name(pair[0]), "to": _link_name(pair[1]),
                        "rules": _link_text(view, definition, lines, pair, pairs_in),
                        "id": f"edge_{ids[pair[0]]}_{ids[pair[1]]}" if plain else f"link_{n}"})
    return {"numbered": True, "entries": entries}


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


def _emit(definition, view: View, layout: Layout, pairs, tag_html, captions, module_size, entries=()) -> Digraph:
    height = layout.height
    table = None
    if entries:
        # Wider than a small diagram when the legend is long, so the page does not become a tall strip.
        lines = sum(1 + len(entry[3]) for entry in entries)
        table, table_w, table_h = _legend_table(entries, max(layout.width, 420.0, 70 * lines ** 0.5))
        height += 36 + table_h
        layout.width = max(layout.width, table_w + 30)
    graph = Digraph("machine")
    graph.attr(layout="nop2", bgcolor="transparent", pad="0.1", bb=f"0,0,{layout.width:.2f},{height:.2f}")
    graph.attr("node", shape="circle", fontname="Helvetica", color=LINE, fixedsize="true")
    graph.attr("edge", fontname="Helvetica", fontsize=str(TAG_SIZE), color=LINE, arrowsize="0.7")
    module_index = {m.name: i for i, m in enumerate(view.modules)}
    identifiers = {}
    for key in view.keys:
        identifiers[key] = f"module_{module_index[key[7:]]}" if key.startswith("module:") else f"state_{definition.states.index(key)}"

    def add_state(target, key):
        x, y, rw, rh = layout.nodes[key]
        if key.startswith("module:"):
            name = key[7:]
            body = "<BR/>".join(f"<B>{html_escape(line)}</B>" for line in captions[key])
            label = f'<{body}<BR/><FONT POINT-SIZE="10">{module_size[name]} states</FONT>>'
            target.node(identifiers[key], label=label, id=identifiers[key], pos=_flip((x, y), height),
                        width=f"{2 * rw / 72:.3f}", height=f"{2 * rh / 72:.3f}", shape="box",
                        style="rounded,filled", fillcolor="#e4e7f4", color="#8b93b8", penwidth="1.6",
                        fontsize="13", fontcolor="#202236")
            return
        room = 1.45 * NODE_R   # width of the text that fits in the circle (inside the inner ring of accept states)
        font = max(5.0, min(14.0, 14.0 * room / max(text_width(key), 1.0)))
        target.node(identifiers[key], label=escape(key), id=identifiers[key], pos=_flip((x, y), height),
                    width=f"{2 * rw / 72:.3f}", height=f"{2 * rw / 72:.3f}", fontsize=f"{font:.1f}",
                    shape="doublecircle" if key in definition.accept else "circle",
                    color="#d14c49" if key in definition.reject else LINE)

    grouped_states = set()
    boxes = {name: (x0, y0, x1, y1, centre, label_lines) for name, x0, y0, x1, y1, centre, label_lines in layout.boxes}
    for number, module in view.expanded:
        if module.name not in boxes:
            continue
        x0, y0, x1, y1, centre, label_lines = boxes[module.name]
        with graph.subgraph(name=f"cluster_{number}") as cluster:
            label = "<" + "<BR/>".join(html_escape(line) for line in label_lines) + ">"
            cluster.attr(label=label, id=f"group_{number}", labelloc="t",
                         bb=f"{x0:.2f},{height - y1:.2f},{x1:.2f},{height - y0:.2f}", lp=_flip(centre, height),
                         style="rounded,filled", color="#8b93b8", fillcolor="#e4e7f4",
                         fontname="Helvetica", fontsize="13", fontcolor="#202236", penwidth="1.6")
            for key in view.keys:
                if key in module.members and key not in grouped_states:
                    add_state(cluster, key)
                    grouped_states.add(key)
    for key in view.keys:
        if key not in grouped_states:
            add_state(graph, key)

    if table:
        graph.node("legend", shape="plaintext", fixedsize="false", label="<" + table + ">", id="legend",
                   pos=_flip((layout.width / 2, layout.height + 36 + table_h / 2), height))
    if layout.start:
        graph.node("start_arrow", shape="point", label="", width="0.04", height="0.04", pos=_flip(layout.start[0], height))
        graph.edge("start_arrow", identifiers[view.start], pos=_bezier(layout.start, height))
    for n, pair in enumerate(pairs, 1):
        source, target = pair
        if source == target:
            points = layout.loops[source]
            path = f"e,{_flip(points[-1], height)} " + " ".join(_flip(p, height) for p in points[:-1])
        else:
            path = _bezier(layout.wires[pair], height)
        plain = not (source.startswith("module:") or target.startswith("module:"))
        edge_id = (f"edge_{definition.states.index(source)}_{definition.states.index(target)}" if plain else f"link_{n}")
        colour, line_style = EDGE_STYLES[(n - 1) % len(EDGE_STYLES)]
        tag = tag_html[pair].replace(f'COLOR="{LINE}"', f'COLOR="{colour}"').replace("<FONT POINT-SIZE", f'<FONT COLOR="{colour}" POINT-SIZE')
        graph.edge(identifiers[source], identifiers[target], label="<" + tag + ">",
                   lp=_flip(layout.tags[pair], height), pos=path, id=edge_id,
                   color=colour, fontcolor=colour, style=line_style)
    return graph
