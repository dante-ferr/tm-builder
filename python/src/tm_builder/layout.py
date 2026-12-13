"""Grid layout with bundled orthogonal routing for state diagrams.

The pipeline is deterministic and pure Python:

1. Group boxes ("blocks") are packed on a coarse grid whose shape stays roughly
   screen-like; strongly linked blocks end up close together.
2. Inside each block, states are assigned to grid cells so linked states are
   neighbours (chains and rings fold into compact shapes).
3. The cell grid is wrapped by *channels*: lanes between rows and columns.
   Every transition is routed along channels with right angles. Transitions
   that share a target may share a lane (a bundle); wires heading to different
   states never overlap.
4. Lanes are split into tracks, channels get exactly as wide as they need, and
   transition tags are placed on the wires without covering anything else.

``build_layout`` returns plain geometry; ``diagram.py`` turns it into DOT with
pinned positions so Graphviz only draws.
"""

from __future__ import annotations

import heapq
import math
import random
from collections import defaultdict, deque
from dataclasses import dataclass, field

# Geometry, in points.
WIRE_GAP = 14.0      # least distance between two parallel wires (lanes, and wire ends on a side of a state)
BORDER_GAP = 20.0    # least distance between a wire and a module border
TRACK = WIRE_GAP     # distance between neighbouring lanes
BAND_MARGIN = 9.0    # free space between the outer lanes of a channel and the states beside it
CHAN_MIN = 80.0      # channel between two cells: room for arrows and tags
GAP_MIN = 28.0       # margin around the diagram
MODULE_GAP = 120.0   # channel between two group boxes, or a box and loose states
IN_MIN = 32.0        # channel just inside a group box
NODE_R = 24.0
ATTACH = 6.5         # wire spacing assumed when sizing states before routing; they grow later if needed
START_PAD = 38.0     # space left of the start state
LOOP_H = 40.0        # self-loop height
ARROW = 7.0          # arrowhead length used by the DOT writer
LABEL_LINE = 15.0
TEXT_GAP = 6.0       # least distance between two transition texts

# Costs used while routing (one unit is about ten points of wire).
BEND = 14.0
BEND_STUB = 3.0
CROSS = 9.0
CROWD = 3.5
FOREIGN = 400.0
SHARE = 0.18
PORT_LOAD = 2.5

UP, RIGHT, DOWN, LEFT = range(4)
STEP = ((-1, 0), (0, 1), (1, 0), (0, -1))

Edge = tuple[str, str]
Point = tuple[float, float]


@dataclass
class Spec:
    states: list[str]                           # node keys
    start: str | None
    groups: list[tuple[str, list[str]]]         # expanded modules, drawn as boxes
    edges: list[Edge]                           # distinct (source, target) pairs
    tag_size: dict[Edge, tuple[float, float]]
    size: dict[str, tuple[float, float]]        # base half width and half height per node
    rect: set[str] = field(default_factory=set)  # rectangular nodes (collapsed modules); others are circles
    tag_beside: bool = False                    # place tags next to wires instead of on them


@dataclass
class Layout:
    width: float
    height: float
    nodes: dict[str, tuple[float, float, float, float]]            # centre x, y, half width, half height
    boxes: list[tuple[str, float, float, float, float, Point, list[str]]]   # name, bbox, label centre, label lines
    wires: dict[Edge, list[Point]]
    tags: dict[Edge, Point]
    loops: dict[str, list[Point]]
    start: list[Point]
    # What every expanded module needs by itself (see Shape); views of one machine agree on the largest of these.
    modules: dict[str, Shape] = field(default_factory=dict)


@dataclass(frozen=True)
class Shape:
    """Inside sizes of one module: widths of the lines between its rows and between its columns (borders included),
    row heights and column widths, and the half sizes of its states. Laid out with at least these sizes, a module
    looks the same in every view that shows it expanded."""
    lines_h: tuple[float, ...]
    lines_v: tuple[float, ...]
    rows: tuple[float, ...]
    cols: tuple[float, ...]
    states: tuple[tuple[str, float, float], ...]
    pads: tuple[tuple[float, ...], tuple[float, ...]] = ((), ())    # room above rows (self-loops), left of columns

    def merge(self, other: Shape | None) -> Shape:
        if other is None or (len(other.lines_h), len(other.lines_v)) != (len(self.lines_h), len(self.lines_v)):
            return self
        most = lambda a, b: tuple(map(max, a, b))
        sizes = {s: (w, h) for s, w, h in other.states}
        states = tuple((s, max(w, sizes.get(s, (0, 0))[0]), max(h, sizes.get(s, (0, 0))[1])) for s, w, h in self.states)
        return Shape(most(self.lines_h, other.lines_h), most(self.lines_v, other.lines_v),
                     most(self.rows, other.rows), most(self.cols, other.cols), states,
                     (most(self.pads[0], other.pads[0]), most(self.pads[1], other.pads[1])))


def text_width(text: str, size: float = 14.0) -> float:
    narrow = sum(1 for c in text if c in "il.:;,'|!jtfr ")
    wide = sum(1 for c in text if c in "mwMW@")
    return (len(text) - narrow - wide) * size * 0.57 + narrow * size * 0.3 + wide * size * 0.85


# ------------------------------------------------------------------------- block grid


@dataclass
class Block:
    name: str | None
    members: list[str]
    index: int
    boxed: bool
    label: list[str] = field(default_factory=list)
    shape: tuple[int, int] = (1, 1)
    origin: tuple[int, int] = (0, 0)       # first cell (row, column) if all blocks shared one grid, for estimates
    at: tuple[int, int] = (0, 0)           # (row, column) in the coarse grid of blocks
    cells: dict[str, tuple[int, int]] = field(default_factory=dict)
    shapes: list[tuple[int, int]] = field(default_factory=list)       # candidate shapes (rows, columns)
    fixed: dict[tuple[int, int], dict[str, tuple[int, int]]] = field(default_factory=dict)   # flow layouts per shape
    # Geometry of the block's own region (see Grid): lines between its rows and columns, cell sizes, spans.
    hb: list = field(default_factory=list)
    vb: list = field(default_factory=list)
    row_r: list = field(default_factory=list)
    col_r: list = field(default_factory=list)
    row_pad: list = field(default_factory=list)
    col_pad: list = field(default_factory=list)
    col_min: list = field(default_factory=list)     # least width of the room right of a column's left padding (self-loop texts)
    row_span: list = field(default_factory=list)
    col_span: list = field(default_factory=list)
    height: float = 0.0
    width: float = 0.0
    natural: tuple = ((), ())       # row heights and column widths before ``Grid.least``
    own_pad: tuple = ((), ())       # row_pad and col_pad before ``Grid.least``


def _shapes(n: int) -> list[tuple[int, int]]:
    if n <= 2:
        return [(1, 1)] if n == 1 else [(1, 2), (2, 1)]
    found = set()
    for rows in range(1, n + 1):
        base = -(-n // rows)
        for columns in (base, base + 1):
            cells = rows * columns
            if cells < n or cells > max(n + 2, int(n * 1.5) + 1):
                continue
            if 0.3 <= columns / rows <= 4.5:
                found.add((rows, columns))
    if not found:
        found.add((1, n))
    ranked = sorted(found, key=lambda s: (round((s[0] * s[1] - n) / n, 2), abs(math.log(s[1] / s[0]))))
    return ranked[:9]


def _screen_shape(n: int, cell_w: float, cell_h: float) -> tuple[int, int]:
    """The grid shape for n states closest to a wide screen."""
    options = _shapes(n)
    return min(options, key=lambda s: abs(math.log(s[1] * cell_w / (s[0] * cell_h) / 1.5)) + 0.4 * (s[0] * s[1] - n) / n)


def _flow_order(spec: Spec, home: dict[str, int], count: int) -> list[int]:
    adjacent = defaultdict(list)
    for a, b in spec.edges:
        if a != b:
            adjacent[a].append(b)
    order: list[int] = []
    seen = {spec.start} if spec.start else set()
    queue: deque[str] = deque([spec.start] if spec.start else [])
    pending = deque(spec.states)
    while queue or len(seen) < len(spec.states):
        if not queue:
            while pending[0] in seen:
                pending.popleft()
            seen.add(pending[0])
            queue.append(pending[0])
        state = queue.popleft()
        if home[state] not in order:
            order.append(home[state])
        for target in adjacent[state]:
            if target not in seen:
                seen.add(target)
                queue.append(target)
    return order + [b for b in range(count) if b not in order]


def _plan_blocks(blocks: list[Block], weights: dict[tuple[int, int], int], order: list[int],
                 cell_w: float, cell_h: float, overhead: float) -> tuple[list[int], list[int], dict[int, tuple[int, int]]]:
    """Place blocks on a grid. Returns row heights, column widths (in cells) and (row, col) per block."""
    count = len(blocks)
    candidates = [b.shapes or _shapes(len(b.members)) for b in blocks]

    def layout_of(assign: list[int], choice: list[int], rows: int, columns: int):
        row_h, col_w, where = [0] * rows, [0] * columns, {}
        for slot, block in enumerate(assign):
            if block >= 0:
                r, c = divmod(slot, columns)
                shape = candidates[block][choice[block]]
                row_h[r] = max(row_h[r], shape[0])
                col_w[c] = max(col_w[c], shape[1])
                where[block] = (r, c)
        return row_h, col_w, where

    def score(assign, choice, rows, columns) -> float:
        row_h, col_w, where = layout_of(assign, choice, rows, columns)
        xs, ys, x, y = [], [], 0.0, 0.0
        for w in col_w:
            xs.append(x + (w * cell_w + overhead) / 2)
            x += w * cell_w + overhead if w else 0
        for h in row_h:
            ys.append(y + (h * cell_h + overhead) / 2)
            y += h * cell_h + overhead if h else 0
        aspect = x / max(y, 1)
        area = math.sqrt(x * y) * (1 + 0.6 * max(0.0, abs(math.log(aspect / 1.5)) - 0.15))
        wire = 0.0
        for (a, b), weight in weights.items():
            (ra, ca), (rb, cb) = where[a], where[b]
            wire += weight ** 0.7 * (abs(xs[ca] - xs[cb]) + abs(ys[ra] - ys[rb]))
        return area + 0.22 * wire

    rng = random.Random(7)
    best = (math.inf, None)
    for columns in range(1, count + 1):
        rows = -(-count // columns)
        if rows * columns - count > 3:
            continue
        slots = rows * columns
        assign = [-1] * slots
        for position, block in enumerate(order):
            r, c = divmod(position, columns)
            if r % 2:
                c = columns - 1 - c
            assign[r * columns + c] = block
        choice = [0] * count
        current = score(assign, choice, rows, columns)
        local = (current, list(assign), list(choice))
        steps = 1800 if count > 1 else 0
        for step in range(steps):
            temperature = current * 0.06 * (1 - step / steps) + 1e-9
            trial_assign, trial_choice = assign, choice
            if rng.random() < 0.65 and slots > 1:
                a, b = rng.sample(range(slots), 2)
                trial_assign = list(assign)
                trial_assign[a], trial_assign[b] = trial_assign[b], trial_assign[a]
            else:
                block = rng.randrange(count)
                trial_choice = list(choice)
                trial_choice[block] = rng.randrange(len(candidates[block]))
            value = score(trial_assign, trial_choice, rows, columns)
            if value < current or rng.random() < math.exp((current - value) / temperature):
                assign, choice, current = trial_assign, trial_choice, value
                if current < local[0]:
                    local = (current, list(assign), list(choice))
        if count == 1:
            # one block: pick the shape closest to a wide screen
            goal = 1.5
            n = len(blocks[0].members)
            shape_best = min(range(len(candidates[0])), key=lambda k: abs(math.log(candidates[0][k][1] * cell_w / (candidates[0][k][0] * cell_h) / goal))
                             + 0.4 * (candidates[0][k][0] * candidates[0][k][1] - n) / n)
            local = (0.0, [0], [shape_best])
        if local[0] < best[0]:
            best = (local[0], (local[1], local[2], rows, columns))
    assign, choice, rows, columns = best[1]
    row_h, col_w, where = layout_of(assign, choice, rows, columns)
    for block in range(count):
        blocks[block].shape = candidates[block][choice[block]]
    # Drop empty rows and columns.
    used_rows = sorted({r for r, _ in where.values()})
    used_cols = sorted({c for _, c in where.values()})
    where = {b: (used_rows.index(r), used_cols.index(c)) for b, (r, c) in where.items()}
    return [row_h[r] for r in used_rows], [col_w[c] for c in used_cols], where


# -------------------------------------------------------------------- cell assignment


def _cell_cost(dr: int, dc: int) -> float:
    dr, dc = abs(dr), abs(dc)
    d = dr + dc
    if d == 1:
        return 1.0
    if dr == 0 or dc == 0:
        return d + 0.6
    return d + 0.9


def _assign_cells(block: Block, internal: dict[str, list[str]], external: dict[str, list[tuple[float, float]]],
                  rng: random.Random, seed: list[str], pull: tuple[float, float] | None, start: str | None,
                  effort: float = 1.0) -> None:
    rows, cols = block.shape
    r0, c0 = block.origin
    cells = [(r0 + r, c0 + c) for r in range(rows) for c in range(cols)]
    snake = []
    for r in range(rows):
        row = [(r0 + r, c0 + c) for c in range(cols)]
        snake.extend(row if r % 2 == 0 else row[::-1])
    position = dict(zip(seed, snake))
    occupied = {cell: state for state, cell in position.items()}
    members = block.members
    n = len(members)

    def local(state: str, cell: tuple[int, int]) -> float:
        total = 0.0
        for other in internal[state]:
            o = position[other]
            total += _cell_cost(cell[0] - o[0], cell[1] - o[1])
        for target in external[state]:
            total += 0.45 * (abs(cell[0] - target[0]) + abs(cell[1] - target[1]))
        if state == start and pull:
            total += 0.6 * (abs(cell[0] - pull[0]) + abs(cell[1] - pull[1]))
        return total

    iterations = int(min(40000, 350 * n + 500) * effort) if n > 1 else 0
    for step in range(iterations):
        temperature = 1.6 * (1 - step / iterations) ** 2 + 0.01
        state = members[rng.randrange(n)]
        target = cells[rng.randrange(len(cells))]
        origin = position[state]
        if target == origin:
            continue
        other = occupied.get(target)
        if other is None:
            delta = local(state, target) - local(state, origin)
            if delta <= 0 or rng.random() < math.exp(-delta / temperature):
                del occupied[origin]
                position[state] = target
                occupied[target] = state
        else:
            before = local(state, origin) + local(other, target)
            position[state], position[other] = target, origin
            delta = local(state, target) + local(other, origin) - before
            if delta <= 0 or rng.random() < math.exp(-delta / temperature):
                occupied[origin], occupied[target] = other, state
            else:
                position[state], position[other] = origin, target
    block.cells = position


def _pair_cost(cells: dict[str, tuple[int, int]], pairs: list[tuple[str, str]]) -> float:
    return sum(_cell_cost(cells[a][0] - cells[b][0], cells[a][1] - cells[b][1]) for a, b in pairs)


def _snake_candidates(members: list[str], internal: dict[str, list[str]], roots: list[str],
                      cell_w: float, cell_h: float):
    """Chain order laid in rows that alternate direction. Returns (options, coverage) where coverage is the
    share of internal links joining neighbours in the chain: near 1 means a regular, repeated structure."""
    n = len(members)
    index = {s: i for i, s in enumerate(members)}
    inside = set(members)
    raw = {s: sorted({t for t in internal[s] if t in inside and t != s}, key=index.get) for s in members}
    hubs = _hubs(members, raw)
    chain = [s for s in members if s not in hubs]
    adjacent = {s: [t for t in raw[s] if t not in hubs] for s in chain}
    pairs = {frozenset((a, b)) for a in chain for b in adjacent[a]}
    if len(chain) < 6 or not pairs:
        return [], 0.0
    start = min([r for r in roots if r in adjacent] or chain, key=lambda s: (len(adjacent[s]), index[s]))
    order, seen = [start], {start}
    while len(order) < len(chain):
        here = order[-1]
        ahead = [t for t in adjacent[here] if t not in seen]
        if not ahead:
            ahead = [t for s in reversed(order) for t in adjacent[s] if t not in seen][:1] or [next(s for s in chain if s not in seen)]
        nxt = min(ahead, key=lambda t: (len(adjacent[t]), index[t]))
        order.append(nxt)
        seen.add(nxt)
    order += hubs
    position = {s: i for i, s in enumerate(order)}
    near = sum(1 for p in pairs if abs(position[min(p, key=position.get)] - position[max(p, key=position.get)]) == 1)
    coverage = near / len(pairs)
    options = []
    for width in range(2, n + 1):
        rows = -(-n // width)
        if rows * width - n >= width or (rows == 1 and n > 7):
            continue
        cells = {}
        for k, s in enumerate(order):
            r, c = divmod(k, width)
            cells[s] = (r, c if r % 2 == 0 else width - 1 - c)
        aspect = width * cell_w / (rows * cell_h)
        options.append((abs(math.log(aspect / 1.5)) + 0.05 * (rows * width - n), (rows, width), cells))
    options.sort(key=lambda o: o[0])
    return [(shape, cells) for _, shape, cells in options[:3]], coverage


def _acyclic_order(members: list[str], follow: dict[str, list[str]], roots: list[str]):
    """Depth-first search from the roots: a topological order and the back edges that close cycles."""
    state: dict[str, int] = {}
    order: list[str] = []
    back: set[tuple[str, str]] = set()
    for root in [r for r in roots if r in follow] + members:
        if root in state:
            continue
        stack = [(root, iter(follow[root]))]
        state[root] = 1
        while stack:
            node, children = stack[-1]
            for child in children:
                if child not in state:
                    state[child] = 1
                    stack.append((child, iter(follow[child])))
                    break
                if state[child] == 1:
                    back.add((node, child))
            else:
                state[node] = 2
                order.append(node)
                stack.pop()
    order.reverse()
    return order, back


def _hubs(members: list[str], links: dict[str, set[str]]) -> list[str]:
    """States linked to a large share of the module (a common exit or sink): not part of any path."""
    n = len(members)
    return [s for s in members if len(links[s]) > max(6, 0.4 * n)]


def _path_rows(members: list[str], internal: dict[str, list[str]], directed: dict[str, list[str]],
               roots: list[str], cell_w: float, cell_h: float) -> list[tuple[tuple[int, int], dict[str, tuple[int, int]]]]:
    """Longest paths as straight rows read left to right. The main path comes first; every other path gets a row
    next to the states it leaves from or rejoins. Paths longer than the row width fold back (zigzag). Hubs go in a
    row of their own below. Returns up to three (shape, cells), best first."""
    inside = set(members)
    links = {s: {t for t in internal[s] if t in inside and t != s} for s in members}
    hubs = _hubs(members, links)
    body = [s for s in members if s not in hubs]
    if not body:
        return []
    follow = {s: [t for t in directed.get(s, ()) if t in inside and t != s and t not in hubs] for s in body}
    order, back = _acyclic_order(body, follow, roots)
    rank = {s: i for i, s in enumerate(order)}
    before: dict[str, list[str]] = {s: [] for s in body}
    for a in body:
        for b in follow[a]:
            if (a, b) not in back:
                before[b].append(a)
    paths: list[list[str]] = []
    left = set(body)
    while left:
        best: dict[str, tuple[int, str | None]] = {}
        for s in order:
            if s in left:
                best[s] = max([(best[p][0] + 1, p) for p in before[s] if p in left] + [(1, None)],
                              key=lambda item: (item[0], -rank[item[1]] if item[1] else 0))
        end = min(left, key=lambda s: (-best[s][0], rank[s]))
        path = [end]
        while best[path[-1]][1] is not None:
            path.append(best[path[-1]][1])
        path.reverse()
        paths.append(path)
        left -= set(path)

    pairs = {frozenset((a, b)) for a in members for b in links[a]}
    pairs = [tuple(p) for p in pairs]
    longest = len(paths[0])
    widths = sorted({min(longest, w) for w in (5, 7, 9)} | ({longest} if longest <= 12 else set()))
    found = []
    for width in widths:
        cells = _place_paths(paths, hubs, links, width)
        rows_used = sorted({r for r, _ in cells.values()})
        cols_used = sorted({c for _, c in cells.values()})
        cells = {s: (rows_used.index(r), cols_used.index(c)) for s, (r, c) in cells.items()}
        shape = (len(rows_used), len(cols_used))
        aspect = shape[1] * cell_w / (shape[0] * cell_h)
        cost = _pair_cost(cells, pairs)
        found.append((cost + 0.6 * len(members) ** 0.5 * abs(math.log(aspect / 1.5)), cost, shape, cells))
    found.sort(key=lambda item: item[0])
    limit = 1.15 * min(item[1] for item in found) + 2
    result, shapes = [], set()
    for _, cost, shape, cells in found:
        if shape not in shapes and cost <= limit and len(result) < 3:
            shapes.add(shape)
            result.append((shape, cells))
    return result


def _place_paths(paths: list[list[str]], hubs: list[str], links: dict[str, set[str]],
                 width: int) -> dict[str, tuple[int, int]]:
    where: dict[str, tuple[int, int]] = {}
    taken: set[tuple[int, int]] = set()

    def trace(r: int, c: int, length: int) -> list[tuple[int, int]]:
        cells, d = [], 1
        for _ in range(length):
            cells.append((r, c))
            if 0 <= c + d < width:
                c += d
            else:
                r, d = r + 1, -d
        return cells

    def cost(states: list[str], cells: list[tuple[int, int]]) -> float:
        total = 0.0
        for s, (r, c) in zip(states, cells):
            for t in links[s]:
                if t in where:
                    total += _cell_cost(r - where[t][0], c - where[t][1])
        return total + 0.4 * cells[0][0]

    for path in paths:
        bottom = max((r for r, _ in taken), default=-1)
        starts = range(width - len(path) + 1) if len(path) <= width else (0,)
        options = []
        for r in range(bottom + 2):
            for c in starts:
                cells = trace(r, c, len(path))
                if not taken.intersection(cells):
                    options.append((cost(path, cells), r, c, cells))
        _, _, _, cells = min(options, key=lambda item: item[:3])
        for s, cell in zip(path, cells):
            where[s] = cell
            taken.add(cell)
    row = max((r for r, _ in taken), default=-1) + 1
    for hub in hubs:
        while all((row, c) in taken for c in range(width)):
            row += 1
        free = [c for c in range(width) if (row, c) not in taken]
        c = min(free, key=lambda c: (cost([hub], [(row, c)]), c))
        where[hub] = (row, c)
        taken.add((row, c))
    return where


def _flow_candidates(members: list[str], successors: dict[str, list[str]], roots: list[str],
                     cell_w: float, cell_h: float) -> list[tuple[tuple[int, int], dict[str, tuple[int, int]], float]]:
    """Layered left-to-right layouts wrapped into bands. Returns (shape, cells, score) best first."""
    inside = set(members)
    follow = {s: [t for t in successors.get(s, ()) if t in inside and t != s] for s in members}
    order, back = _acyclic_order(members, follow, roots)
    layer = {s: 0 for s in members}
    for node in order:
        for child in follow[node]:
            if (node, child) not in back:
                layer[child] = max(layer[child], layer[node] + 1)
    depth = max(layer.values()) + 1
    layers: list[list[str]] = [[] for _ in range(depth)]
    for s in order:
        layers[layer[s]].append(s)
    predecessors: dict[str, list[str]] = {s: [] for s in members}
    for a in members:
        for b in follow[a]:
            predecessors[b].append(a)
    for _ in range(4):
        for sweep, neighbours in ((range(1, depth), predecessors), (range(depth - 2, -1, -1), follow)):
            for k in sweep:
                rank = {s: i for i, s in enumerate(layers[k + (-1 if neighbours is predecessors else 1)])}
                keys = {}
                for position, s in enumerate(layers[k]):
                    ranks = [rank[t] for t in neighbours[s] if t in rank]
                    keys[s] = sum(ranks) / len(ranks) if ranks else position
                layers[k].sort(key=keys.__getitem__)
    pairs = [(a, b) for a in members for b in follow[a]]
    found = []
    for width in range(1, depth + 1):
        cells, row = {}, 0
        for band in range(0, depth, width):
            chunk = layers[band:band + width]
            height = max((len(c) for c in chunk), default=1)
            for col, members_in in enumerate(chunk):
                top = (height - len(members_in)) // 2
                for k, s in enumerate(members_in):
                    cells[s] = (row + top + k, col)
            row += height
        shape = (row, min(width, depth))
        aspect = shape[1] * cell_w / (shape[0] * cell_h)
        score = _pair_cost(cells, pairs) + 1.2 * len(members) ** 0.5 * abs(math.log(aspect / 1.5)) * 2
        found.append((score, shape, cells))
    found.sort(key=lambda item: item[0])
    result, shapes = [], set()
    for score, shape, cells in found:
        if shape not in shapes and len(result) < 3:
            shapes.add(shape)
            result.append((shape, cells, _pair_cost(cells, pairs)))
    return result


# ---------------------------------------------------------------------------- lattice


@dataclass
class Line:
    axis: int            # 0 horizontal line (y), 1 vertical line (x)
    kind: str            # chan (between cells), in (inside a group box), edge (around loose states), gap (street)
    pad: float = 0.0     # reserved on the outer side for group labels
    extra: float = 0.0   # additional minimum width, e.g. for text labels
    pitch: float = TRACK  # distance between lanes; grows where a transition text must fit between two lanes
    room: float = 0.0    # least free space between the outer lanes and the line's edges, for transition texts
    floor: float = 0.0   # least width, set while spacing out the diagram for transition texts
    outer: bool = False  # street along the edge of the diagram
    block: int = -1      # block whose cells the line runs between; -1 for streets
    id: int = 0
    tracks: int = 0
    lo: float = 0.0
    hi: float = 0.0
    verts: list[int] = field(default_factory=list)   # vertices along the line, in order

    @property
    def mid(self) -> float:
        return (self.lo + self.hi) / 2

    @property
    def minimum(self) -> float:
        gap = GAP_MIN if self.outer else MODULE_GAP
        return {"chan": CHAN_MIN, "gap": gap, "in": IN_MIN, "edge": 0.0}[self.kind] + self.pad + self.extra

    @property
    def margin(self) -> float:
        """Space between the outer lanes and the edges of the line; ``in`` and ``gap`` lines touch a module border."""
        return max(self.room, BORDER_GAP if self.kind in ("in", "gap") else BAND_MARGIN + TRACK / 2)

    def width(self) -> float:
        return max(self.floor, self.base())

    def base(self) -> float:
        """Width without the floor set for transition texts."""
        if not self.tracks:
            return self.minimum
        return max(self.minimum, 2 * self.margin + (self.tracks - 1) * self.pitch + self.pad)


@dataclass
class Path:
    verts: list[int]
    dirs: list[int]                  # travel direction of every move: start, between vertices, end
    start_seg: int
    end_seg: int
    start_side: int
    end_side: int
    cost: float = 0.0


@dataclass
class Run:
    edge: Edge
    axis: int          # 0: lies on a horizontal line, 1: on a vertical line
    line: int
    begin: tuple       # ("v", vertex) or ("s", segment): where the run starts and ends along its line
    end: tuple
    lo: float = 0.0
    hi: float = 0.0
    track: int = 0
    ports: list[tuple[int, int]] = field(default_factory=list)            # (port segment, lean)
    joins: list[tuple[Run, int]] = field(default_factory=list)            # on a street: (run in a block, lean)
    stubs: list[tuple[float, int]] = field(default_factory=list)   # (position, -1 state before line / +1 after)


def compatible(a: Edge, b: Edge) -> bool:
    """Only wires into the same state (fan-in) may overlap: a shared lane then still has one destination."""
    return a != b and a[1] == b[1]


class Grid:
    """Module regions, the streets between them, and the segment graph used for routing.

    Every block sits in one cell of a coarse grid (``Block.at``). Its rows, columns and the channels between them
    are sized by that block alone, so a module is spaced the same in every view it appears in. Streets run between
    the coarse rows and columns across the whole diagram. A block's channels end at the streets around it: a wire
    from one module to another turns into a street and out of it again."""

    def __init__(self, spec: Spec, blocks: list[Block], rows: int, cols: int, cell_of: dict[str, tuple[int, int]],
                 home: dict[str, int], loops: set[str], size: dict[str, tuple[float, float]]):
        self.spec, self.blocks = spec, blocks
        self.loop_states = loops
        self.boxed = [b for b in blocks if b.boxed]
        self.cell_of, self.home = cell_of, home
        self.rows, self.cols = rows, cols
        self.lines: list[Line] = []
        self.hs = [self._line(0, "gap", outer=k in (0, rows)) for k in range(rows + 1)]
        self.vs = [self._line(1, "gap", outer=k in (0, cols)) for k in range(cols + 1)]
        for b in blocks:
            h, w = b.shape
            border = "in" if b.boxed else "edge"
            label = len(b.label) * LABEL_LINE + 8 if b.boxed else 0.0
            b.hb = [self._line(0, border if k in (0, h) else "chan", pad=label if k == 0 else 0.0, block=b.index)
                    for k in range(h + 1)]
            b.vb = [self._line(1, border if k in (0, w) else "chan", block=b.index) for k in range(w + 1)]
            b.row_r, b.col_r = [NODE_R] * h, [NODE_R] * w
            b.row_pad, b.col_pad = [0.0] * h, [0.0] * w
            b.col_min = [0.0] * w
        self.occupied = {(home[s], r, c): s for s, (r, c) in cell_of.items()}
        self.least: dict[int, Shape] = {}
        self.fit(size)
        for s, (r, c) in cell_of.items():
            b = blocks[home[s]]
            if s in loops:
                b.row_pad[r] = max(b.row_pad[r], 0.8 * LOOP_H + spec.tag_size[(s, s)][1] + 16)
                b.col_min[c] = max(b.col_min[c], spec.tag_size[(s, s)][0] + 20)   # the text above a loop stays in its column
            if s == spec.start:
                b.col_pad[c] = START_PAD
        for b in blocks:
            b.own_pad = (list(b.row_pad), list(b.col_pad))
        self.layout_axes()          # nominal geometry, used for segment costs
        self._build_graph()

    def _line(self, axis: int, kind: str, **more) -> Line:
        line = Line(axis, kind, id=len(self.lines), **more)
        self.lines.append(line)
        return line

    def _build_graph(self):
        self.verts: list[tuple[int, int]] = []          # (horizontal line, vertical line)
        self.vertex: dict[tuple[int, int], int] = {}

        def add(h: Line, v: Line):
            if (h.id, v.id) not in self.vertex:
                self.vertex[(h.id, v.id)] = len(self.verts)
                h.verts.append(len(self.verts))
                v.verts.append(len(self.verts))
                self.verts.append((h.id, v.id))
        for h in self.hs:
            for v in self.vs:
                add(h, v)
        for b in self.blocks:
            R, C = b.at
            for h in b.hb:
                add(h, self.vs[C])
                add(h, self.vs[C + 1])
                for v in b.vb:
                    add(h, v)
            for v in b.vb:
                add(self.hs[R], v)
                add(self.hs[R + 1], v)
        for line in self.lines:
            line.verts.sort(key=lambda n: self.lines[self.verts[n][1 - line.axis]].mid)
        self.vx = [self.lines[v].mid for _, v in self.verts]
        self.vy = [self.lines[h].mid for h, _ in self.verts]
        self.seg_line: list[int] = []
        self.seg_ends: list[tuple[int, int]] = []
        self.nbr: list[list] = [[None] * 4 for _ in self.verts]
        for line in self.lines:
            forward, back = (RIGHT, LEFT) if line.axis == 0 else (DOWN, UP)
            for a, b in zip(line.verts, line.verts[1:]):
                seg = len(self.seg_line)
                self.seg_line.append(line.id)
                self.seg_ends.append((a, b))
                self.nbr[a][forward] = (b, seg)
                self.nbr[b][back] = (a, seg)
        # Crossings inside a group box belong to it.
        self.owner = [-1] * len(self.verts)
        for b in self.boxed:
            for h in b.hb:
                for v in b.vb:
                    self.owner[self.vertex[(h.id, v.id)]] = b.index
        self.centre = {s: self.node_centre(s) for s in self.cell_of}

    def fit(self, size: dict[str, tuple[float, float]]):
        for b in self.blocks:
            b.row_r, b.col_r = [NODE_R] * b.shape[0], [NODE_R] * b.shape[1]
        for s, (r, c) in self.cell_of.items():
            b = self.blocks[self.home[s]]
            b.col_r[c] = max(b.col_r[c], size[s][0])
            b.row_r[r] = max(b.row_r[r], size[s][1])

    def layout_axes(self):
        """Assign coordinates from the current track counts: each block by itself, then the streets around them."""
        def place(lines, sizes, least_lines, least_sizes):
            at, spans = 0.0, []
            for k, line in enumerate(lines):
                line.lo, line.hi = at, at + max(line.width(), least_lines[k] if least_lines else 0.0)
                at = line.hi
                if k < len(sizes):
                    size = max(sizes[k], least_sizes[k] if least_sizes else 0.0)
                    spans.append((at, at + size))
                    at += size
            return spans, at

        row_h, col_w = [0.0] * self.rows, [0.0] * self.cols
        for b in self.blocks:
            least = self.least.get(b.index)
            b.row_pad, b.col_pad = (list(pad) for pad in b.own_pad)
            if least and least.pads[0]:
                b.row_pad = list(map(max, b.row_pad, least.pads[0]))
                b.col_pad = list(map(max, b.col_pad, least.pads[1]))
            rows = [2 * r + p for r, p in zip(b.row_r, b.row_pad)]
            cols = [max(2 * r + p, m + p) for r, p, m in zip(b.col_r, b.col_pad, b.col_min)]
            b.natural = (rows, cols)
            b.row_span, b.height = place(b.hb, rows, least and least.lines_h, least and least.rows)
            b.col_span, b.width = place(b.vb, cols, least and least.lines_v, least and least.cols)
            row_h[b.at[0]] = max(row_h[b.at[0]], b.height)
            col_w[b.at[1]] = max(col_w[b.at[1]], b.width)

        def streets(lines, sizes):
            at, starts = 0.0, []
            for k, line in enumerate(lines):
                line.lo, line.hi = at, at + line.width()
                at = line.hi
                if k < len(sizes):
                    starts.append(at)
                    at += sizes[k]
            return starts, at
        top, self.height = streets(self.hs, row_h)
        left, self.width = streets(self.vs, col_w)
        for b in self.blocks:
            dy, dx = top[b.at[0]], left[b.at[1]]
            for line in b.hb:
                line.lo, line.hi = line.lo + dy, line.hi + dy
            for line in b.vb:
                line.lo, line.hi = line.lo + dx, line.hi + dx
            b.row_span = [(lo + dy, hi + dy) for lo, hi in b.row_span]
            b.col_span = [(lo + dx, hi + dx) for lo, hi in b.col_span]

    def node_centre(self, state: str) -> Point:
        """The middle of a state's cell, below the room kept for a self-loop or right of the start arrow."""
        b, (r, c) = self.blocks[self.home[state]], self.cell_of[state]
        (x0, x1), (y0, y1) = b.col_span[c], b.row_span[r]
        return ((x0 + b.col_pad[c] + x1) / 2, (y0 + b.row_pad[r] + y1) / 2)

    def shapes(self, size: dict[str, tuple[float, float]]) -> dict[str, Shape]:
        """What every boxed block needs by itself in the current geometry."""
        result = {}
        for b in self.boxed:
            rows, cols = b.natural
            result[b.name] = Shape(tuple(line.width() for line in b.hb), tuple(line.width() for line in b.vb),
                                   tuple(rows), tuple(cols), tuple((s, *size[s]) for s in b.members),
                                   (tuple(b.own_pad[0]), tuple(b.own_pad[1])))
        return result

    def streets(self, axis: int) -> list[Line]:
        return self.hs if axis == 0 else self.vs

    def track_coord(self, line: int, track: int) -> float:
        ln = self.lines[line]
        lo = ln.lo + ln.pad
        return lo + (ln.hi - lo - ln.tracks * ln.pitch) / 2 + (track + 0.5) * ln.pitch

    def point(self, line: int, ref: tuple) -> float:
        """Position along a line of a vertex ("v", n) or of the middle of a segment ("s", n), in the current geometry."""
        if ref[0] == "s":
            a, b = self.seg_ends[ref[1]]
            return (self.point(line, ("v", a)) + self.point(line, ("v", b))) / 2
        return self.lines[self.verts[ref[1]][1 - self.lines[line].axis]].mid

    # -- segments -------------------------------------------------------------------
    def seg_length(self, seg: int) -> float:
        a, b = self.seg_ends[seg]
        return (abs(self.vx[a] - self.vx[b]) + abs(self.vy[a] - self.vy[b])) / 10

    def endpoints(self, seg: int):
        a, b = self.seg_ends[seg]
        return a, b, self.lines[self.seg_line[seg]].axis == 0

    def move(self, v: int, d: int):
        return self.nbr[v][d]

    def _at(self, h: Line, v: Line) -> int:
        return self.vertex[(h.id, v.id)]

    def ports(self, state: str, loops: set[str]) -> dict[int, int]:
        b, (r, c) = self.blocks[self.home[state]], self.cell_of[state]
        top, bottom, left, right = b.hb[r], b.hb[r + 1], b.vb[c], b.vb[c + 1]
        result = {
            UP: self.nbr[self._at(top, left)][RIGHT][1],
            DOWN: self.nbr[self._at(bottom, left)][RIGHT][1],
            LEFT: self.nbr[self._at(top, left)][DOWN][1],
            RIGHT: self.nbr[self._at(top, right)][DOWN][1],
        }
        if state in loops:
            del result[UP]
        return result

    # -- straight connections ---------------------------------------------------------
    def straight_cells(self, a: str, b: str) -> list[tuple[int, int]] | None:
        """Cells between two states in one row or column of the same block, or None if they cannot be joined."""
        if self.home[a] != self.home[b]:
            return None
        (ra, ca), (rb, cb) = self.cell_of[a], self.cell_of[b]
        if ra == rb:
            lo, hi = sorted((ca, cb))
            between = [(ra, c) for c in range(lo + 1, hi)]
        elif ca == cb:
            lo, hi = sorted((ra, rb))
            between = [(r, ca) for r in range(lo + 1, hi)]
        else:
            return None
        if ca == cb and (a if ra > rb else b) in self.loop_states:
            return None        # the top of a looping state belongs to its self-loop
        block = self.home[a]
        if any((block, r, c) in self.occupied for r, c in between):
            return None
        return between

    def straight_crossings(self, a: str, b: str) -> list[int]:
        """Segments crossed by a straight wire between two aligned cells."""
        blk = self.blocks[self.home[a]]
        (ra, ca), (rb, cb) = self.cell_of[a], self.cell_of[b]
        if ra == rb:
            lo, hi = sorted((ca, cb))
            return [self.nbr[self._at(blk.hb[ra], blk.vb[k])][DOWN][1] for k in range(lo + 1, hi + 1)]
        lo, hi = sorted((ra, rb))
        return [self.nbr[self._at(blk.hb[k], blk.vb[ca])][RIGHT][1] for k in range(lo + 1, hi + 1)]


class Router:
    def __init__(self, grid: Grid, loops: set[str], id_of: dict[Edge, int], home: dict[str, int]):
        self.grid, self.loops, self.id_of, self.home = grid, loops, id_of, home
        self.edge_of = {n: e for e, n in id_of.items()}
        self.use: dict[int, dict[int, int]] = defaultdict(dict)    # segment -> {edge id: direction sign}
        self.cross_seg: dict[int, int] = defaultdict(int)
        self.through: dict[tuple, int] = defaultdict(int)
        # Wires leaving and entering each side of a state. Wires into the same state merge into one lane near it,
        # so they do not push each other to other sides; every other wire end does.
        self.out_load: dict[tuple, int] = defaultdict(int)
        self.in_load: dict[tuple, int] = defaultdict(int)
        self.port_cache = {s: grid.ports(s, loops) for s in grid.cell_of}
        self.paths: dict[Edge, Path] = {}
        self.straight: dict[Edge, list[int]] = {}

    def zone_cost(self, edge: Edge, v: int) -> float:
        own = self.grid.owner[v]
        a, b = self.home[edge[0]], self.home[edge[1]]
        if own >= 0:
            return 0.0 if own in (a, b) else FOREIGN
        if a == b and self.grid.blocks[a].boxed:
            return FOREIGN / 2
        return 0.0

    def usage_cost(self, edge: Edge, seg: int, sign: int) -> float:
        others = self.use[seg]
        length = self.grid.seg_length(seg)
        me = self.id_of[edge]
        crossing = CROSS * 0.5 * self.cross_seg[seg]
        if not others:
            return length + crossing
        if any(o != me and compatible(edge, self.edge_of[o]) and s == sign for o, s in others.items()):
            return length * SHARE
        return length + CROWD * sum(1 for o in others if o != me) + crossing

    def find_path(self, edge: Edge) -> Path | None:
        g = self.grid
        a, b = edge
        targets = {seg: side for side, seg in self.port_cache[b].items()}
        heap: list = []
        best: dict[tuple[int, int, int], float] = {}
        parent: dict[tuple[int, int, int], object] = {}
        counter = 0
        for side, seg in self.port_cache[a].items():
            v1, v2, horizontal = g.endpoints(seg)
            half = g.seg_length(seg) / 2
            base = half + BEND_STUB + PORT_LOAD * (self.out_load[(a, side)] + self.in_load[(a, side)])
            for v, d in ((v2, RIGHT if horizontal else DOWN), (v1, LEFT if horizontal else UP)):
                cost = base + self.zone_cost(edge, v)
                key = (v, d)
                if cost < best.get(key, math.inf):
                    best[key] = cost
                    parent[key] = ("start", side, seg)
                    counter += 1
                    heapq.heappush(heap, (cost, counter, key))
        finish: tuple[float, object] = (math.inf, None)
        while heap:
            cost, _, key = heapq.heappop(heap)
            if cost >= finish[0]:
                break
            if cost > best.get(key, math.inf):
                continue
            v, d = key
            for nd in (d, (d + 1) % 4, (d + 3) % 4):
                step = g.move(v, nd)
                if step is None:
                    continue
                nv, seg = step
                sign = 1 if nd in (RIGHT, DOWN) else -1
                turn = 0.0
                if nd != d:
                    turn = BEND
                else:
                    other = "v" if d in (LEFT, RIGHT) else "h"
                    turn = CROSS * self.through[(v, other)]
                seg_cost = self.usage_cost(edge, seg, sign)
                if seg in targets:
                    side = targets[seg]
                    total = cost + turn + seg_cost / 2 + BEND_STUB + PORT_LOAD * self.out_load[(b, side)]
                    if total < finish[0]:
                        finish = (total, (key, nd, seg, side))
                total = cost + turn + seg_cost + self.zone_cost(edge, nv)
                nkey = (nv, nd)
                if total < best.get(nkey, math.inf):
                    best[nkey] = total
                    parent[nkey] = key
                    counter += 1
                    heapq.heappush(heap, (total, counter, nkey))
        if finish[1] is None:
            return None
        total, (key, nd, end_seg, end_side) = finish
        chain = []
        node = key
        while parent[node][0] != "start":
            chain.append(node)
            node = parent[node]
        chain.append(node)
        _, start_side, start_seg = parent[node]
        chain.reverse()
        verts = [k[0] for k in chain]
        dirs = [k[1] for k in chain] + [nd]
        return Path(verts, dirs, start_seg, end_seg, start_side, end_side, total)

    def _segments(self, path: Path):
        yield path.start_seg, path.dirs[0]
        for k in range(len(path.verts) - 1):
            yield self.grid.move(path.verts[k], path.dirs[k + 1])[1], path.dirs[k + 1]
        yield path.end_seg, path.dirs[-1]

    def add(self, edge: Edge, path: Path, amount: int = 1):
        me = self.id_of[edge]
        self.out_load[(edge[0], path.start_side)] += amount
        self.in_load[(edge[1], path.end_side)] += amount
        for seg, d in self._segments(path):
            if amount > 0:
                self.use[seg][me] = 1 if d in (RIGHT, DOWN) else -1
            else:
                self.use[seg].pop(me, None)
        for k, v in enumerate(path.verts):
            if path.dirs[k + 1] == path.dirs[k]:
                self.through[(v, "h" if path.dirs[k] in (LEFT, RIGHT) else "v")] += amount

    def add_straight(self, edge: Edge, amount: int = 1):
        if amount > 0:
            self.straight[edge] = self.grid.straight_crossings(*edge)
        for seg in self.straight[edge]:
            self.cross_seg[seg] += amount
        if amount < 0:
            del self.straight[edge]

    def straight_cost(self, edge: Edge) -> float:
        a, b = edge
        (ra, ca), (rb, cb) = self.grid.cell_of[a], self.grid.cell_of[b]
        cells = abs(ra - rb) + abs(ca - cb)
        crossing = sum(len(self.use[s]) for s in self.grid.straight_crossings(a, b))
        return 5.4 * cells + CROSS * crossing

    def route_all(self, rounds: int = 4):
        g = self.grid
        edges = [e for e in self.id_of if e[0] != e[1]]

        def span(e):
            (xa, ya), (xb, yb) = g.centre[e[0]], g.centre[e[1]]
            return round((abs(xa - xb) + abs(ya - yb)) / 40)
        edges.sort(key=lambda e: (span(e), self.id_of[e]))
        for _ in range(rounds):
            for edge in edges:
                if edge in self.paths:
                    self.add(edge, self.paths.pop(edge), -1)
                if edge in self.straight:
                    self.add_straight(edge, -1)
                routed = self.find_path(edge)
                if g.straight_cells(*edge) is not None and (routed is None or self.straight_cost(edge) <= routed.cost):
                    self.add_straight(edge, 1)
                else:
                    self.paths[edge] = routed
                    self.add(edge, routed, 1)


# --------------------------------------------------------------------------- main


def build_layout(spec: Spec, least: dict[str, Shape] | None = None, plan: tuple | None = None) -> Layout:
    """Lay out a diagram. ``least`` gives modules (by name) at least these inside sizes; ``plan`` is ``route(spec)``
    if already known."""
    return assemble(plan or route(spec), least)


def route(spec: Spec) -> tuple:
    """Place blocks and states and route every wire; ``assemble`` then turns the result into geometry."""
    states = spec.states
    known = set(states)
    boxed_groups = [(name, [s for s in members if s in known]) for name, members in spec.groups]
    grouped = {s for _, members in boxed_groups for s in members}
    blocks = [Block(name, members, 0, True) for name, members in boxed_groups if members]
    rest = [s for s in states if s not in grouped]
    if rest:
        blocks.append(Block(None, rest, 0, False))
    for i, b in enumerate(blocks):
        b.index = i
    home = {s: b.index for b in blocks for s in b.members}
    edges = list(spec.edges)
    id_of = {e: n for n, e in enumerate(edges)}
    loops = {a for a, b in edges if a == b and a not in spec.rect}
    degree: dict[str, int] = defaultdict(int)
    for a, b in edges:
        if a != b:
            degree[a] += 1
            degree[b] += 1
    size: dict[str, tuple[float, float]] = {}
    for s in states:
        rw, rh = spec.size[s]
        if s in spec.rect:
            size[s] = (rw, max(rh, ATTACH * math.ceil((degree[s] + 1) / 2) / 2 + 6))
        else:
            r = max(rw, ATTACH * math.ceil((degree[s] + 1) / 3) / 2 + 5)
            size[s] = (r, r)

    cell_w, cell_h = 92.0, 86.0
    internal: dict[str, list[str]] = {s: [] for s in states}
    external: dict[str, list[str]] = {s: [] for s in states}
    directed: dict[str, list[str]] = {s: [] for s in states}
    entered: set[str] = set()
    for a, b in edges:
        if a != b:
            target = internal if home[a] == home[b] else external
            target[a].append(b)
            target[b].append(a)
            if home[a] == home[b]:
                directed[a].append(b)
            else:
                entered.add(b)
    if spec.start:
        entered.add(spec.start)

    # Choose, for every module: a folded chain, rows of paths, or (small modules) a flow layout or a folded grid.
    use_flow: set[int] = set()
    rng_probe = random.Random(5)
    for b in blocks:
        n = len(b.members)
        if n <= 2:
            continue
        roots = [s for s in b.members if s in entered] or b.members[:1]
        chain, coverage = _snake_candidates(b.members, internal, roots, cell_w, cell_h)
        if chain and coverage >= 0.8:
            use_flow.add(b.index)
            b.shapes = [shape for shape, _ in chain]
            b.fixed = dict(chain)
            continue
        if n >= 6:
            rows = _path_rows(b.members, internal, directed, roots, cell_w, cell_h)
            if rows:
                use_flow.add(b.index)
                b.shapes = [shape for shape, _ in rows]
                b.fixed = dict(rows)
                continue
        options = _flow_candidates(b.members, directed, roots, cell_w, cell_h)
        flow_shape, _, flow_cost = options[0]
        pairs = [(x, y) for x in b.members for y in directed[x]]
        probe = Block(b.name, b.members, b.index, b.boxed, shape=flow_shape)
        _assign_cells(probe, {s: internal[s] for s in b.members}, {s: [] for s in b.members}, rng_probe,
                      list(b.members), None, None, effort=0.4)
        grid_cost = _pair_cost(probe.cells, pairs)
        if flow_cost <= 1.25 * grid_cost + 1:
            use_flow.add(b.index)
            b.shapes = [shape for shape, _, _ in options]
            b.fixed = {shape: cells for shape, cells, _ in options}
    # A module keeps its own shape whatever else is shown, so it looks the same in every view.
    for b in blocks:
        if b.boxed:
            b.shapes = b.shapes[:1] or [_screen_shape(len(b.members), cell_w, cell_h)]

    weights: dict[tuple[int, int], int] = defaultdict(int)
    for a, b in edges:
        if home[a] != home[b]:
            weights[(min(home[a], home[b]), max(home[a], home[b]))] += 1
    row_h, col_w, where = _plan_blocks(blocks, weights, _flow_order(spec, home, len(blocks)), cell_w, cell_h, 100.0)
    row_start = [sum(row_h[:i]) for i in range(len(row_h))]
    col_start = [sum(col_w[:i]) for i in range(len(col_w))]
    for b in blocks:
        r, c = where[b.index]
        b.at = (r, c)
        b.origin = (row_start[r], col_start[c])
        if b.boxed:
            width, lines, current = max(80.0, b.shape[1] * cell_w - 24), [], ""
            for word in b.name.split():
                trial = (current + " " + word).strip()
                if current and text_width(trial, 13) > width:
                    lines.append(current)
                    current = word
                else:
                    current = trial
            b.label = lines + [current]

    # Cell assignment. Modules are placed by their own links only, so they look the same in every view; loose
    # states (and collapsed modules) also lean towards what they link to.
    where_cell: dict[str, tuple[float, float]] = {}
    for b in blocks:
        centre = (b.origin[0] + (b.shape[0] - 1) / 2, b.origin[1] + (b.shape[1] - 1) / 2)
        for s in b.members:
            where_cell[s] = centre
    for b in blocks:
        if b.index in use_flow:
            b.cells = {s: (b.origin[0] + r, b.origin[1] + c) for s, (r, c) in b.fixed[b.shape].items()}
            where_cell.update(b.cells)
    start_block = blocks[home[spec.start]] if spec.start else None
    for b in sorted(blocks, key=lambda b: not b.boxed):
        if b.index in use_flow:
            continue
        seen, seed = set(), []
        roots = [s for s in b.members if s == spec.start or any(home[o] != b.index for o in external[s])]
        queue = deque(roots or b.members[:1])
        seen.update(queue)
        while queue or len(seen) < len(b.members):
            if not queue:
                nxt = next(s for s in b.members if s not in seen)
                seen.add(nxt)
                queue.append(nxt)
            s = queue.popleft()
            seed.append(s)
            for o in internal[s]:
                if o not in seen:
                    seen.add(o)
                    queue.append(o)
        ext = {s: [] if b.boxed else [where_cell[o] for o in external[s]] for s in b.members}
        rng = random.Random(11)
        for _ in range(3):
            _assign_cells(b, {s: internal[s] for s in b.members}, ext, rng, seed,
                          (-1.5, -1.5) if b is start_block else None, spec.start)
        where_cell.update(b.cells)
    cell_of = {s: (int(where_cell[s][0]) - b.origin[0], int(where_cell[s][1]) - b.origin[1])
               for b in blocks for s in b.members}

    grid = Grid(spec, blocks, len(row_h), len(col_w), cell_of, home, loops, size)
    router = Router(grid, loops, id_of, home)
    router.route_all()
    return spec, grid, router, size, loops, id_of


def assemble(plan: tuple, least: dict[str, Shape] | None = None) -> Layout:
    spec, grid, router, size, loops, id_of = plan
    grid.least = {b.index: least[b.name] for b in grid.boxed if least and b.name in least}
    return _assemble(spec, grid, router, dict(size), loops, id_of)


# ------------------------------------------------------------------------ geometry


def _runs(grid: Grid, router: Router) -> dict[Edge, list[Run]]:
    result = {}
    for edge, path in router.paths.items():
        moves = list(router._segments(path))
        runs: list[Run] = []
        for k, (seg, d) in enumerate(moves):
            line = grid.seg_line[seg]
            a, b = grid.seg_ends[seg]
            begin, end = (("v", a), ("v", b)) if d in (RIGHT, DOWN) else (("v", b), ("v", a))
            if k == 0:
                begin = ("s", seg)
            if k == len(moves) - 1:
                end = ("s", seg)
            if runs and runs[-1].line == line:
                runs[-1].end = end
            else:
                runs.append(Run(edge, grid.lines[line].axis, line, begin, end))
        # Where the wire leaves or enters its state; a state attached on its right or bottom side lies before the line.
        runs[0].ports.append((moves[0][0], -1 if path.start_side in (RIGHT, DOWN) else 1))
        runs[-1].ports.append((moves[-1][0], -1 if path.end_side in (RIGHT, DOWN) else 1))
        # Where it turns from a street into a block: blocks left of or above the street lie before it.
        for k, run in enumerate(runs):
            street = grid.lines[run.line]
            if street.block >= 0:
                continue
            for other in runs[k - 1:k] + runs[k + 1:k + 2]:
                block = grid.lines[other.line].block
                if block >= 0:
                    at = grid.blocks[block].at[street.axis]
                    run.joins.append((other, -1 if at < grid.streets(street.axis).index(street) else 1))
        result[edge] = runs
    return result


def _measure(grid: Grid, runs: list[Run]) -> None:
    """Positions of runs and their stubs along their lines, in the current geometry."""
    for run in runs:
        a, b = grid.point(run.line, run.begin), grid.point(run.line, run.end)
        run.lo, run.hi = min(a, b), max(a, b)
        run.stubs = [(grid.point(run.line, ("s", seg)), lean) for seg, lean in run.ports]
        run.stubs += [(grid.track_coord(other.line, other.track), lean) for other, lean in run.joins]


def _order_tracks(tracks: list[list[Run]]) -> list[list[Run]]:
    """Put tracks with a stub to the side before the line ahead of tracks with a stub to the side after it, where
    the two stubs are closer than WIRE_GAP along the line. Otherwise they run over or along each other: stubs to
    states at the same spot, or turns into the blocks on both sides of a street. When the wanted order is
    contradictory, the tracks that wait on the fewest others go first; stubs into states that still pass each other
    are shifted apart later (``_attach_offsets``)."""
    after: dict[int, set[int]] = defaultdict(set)
    ends = sorted((position, side, t) for t, members in enumerate(tracks) for m in members for position, side in m.stubs)
    for k, (position, side, t) in enumerate(ends):
        for other_position, other, u in ends[k + 1:]:
            if other_position - position >= WIRE_GAP - 1e-6:
                break
            if t != u and side != other:
                before, later = (t, u) if side < 0 else (u, t)
                after[before].add(later)
    if not after:
        return tracks
    blocked = [0] * len(tracks)
    for t, later in after.items():
        for u in later:
            blocked[u] += 1
    order, done = [], set()
    while len(order) < len(tracks):
        t = min((u for u in range(len(tracks)) if u not in done), key=lambda u: (blocked[u], u))
        order.append(t)
        done.add(t)
        for u in after.get(t, ()):
            blocked[u] -= 1
    return [tracks[t] for t in order]


def _assign_tracks(grid: Grid, runs: list[Run], id_of: dict[Edge, int]) -> None:
    by_line: dict[int, list[Run]] = defaultdict(list)
    for run in runs:
        by_line[run.line].append(run)
    for index, members_of_line in by_line.items():
        members_of_line.sort(key=lambda r: (r.lo, -r.hi, id_of[r.edge]))
        tracks: list[list[Run]] = []
        for run in members_of_line:
            for members in tracks:
                if all(m.hi < run.lo or m.lo > run.hi or compatible(m.edge, run.edge) for m in members):
                    members.append(run)
                    break
            else:
                tracks.append([run])
        tracks = _order_tracks(tracks)
        for t, members in enumerate(tracks):
            for m in members:
                m.track = t
        grid.lines[index].tracks = len(tracks)


SPACING_ROUNDS = 16
FAILURE_AREA = 300000.0      # area of diagram one failed text is worth


def _assemble(spec: Spec, grid: Grid, router: Router, size, loops, id_of) -> Layout:
    """Lay the diagram out, then space it out where a transition text found no clear spot: lines with such texts get
    lanes far enough apart (and room beside them) for the text, and short stretches of wire get longer."""
    growth: dict[int, list[float]] = {}          # line id -> pitch, room, floor
    best, stalled, fewest = None, 0, None
    for _ in range(SPACING_ROUNDS):
        for line in grid.lines:
            line.pitch, line.room, line.floor = TRACK, 0.0, 0.0
            if line.id in growth:
                line.pitch, line.room, line.floor = growth[line.id]
        layout, runs_by_edge, failed = _assemble_once(spec, grid, router, dict(size), loops, id_of)
        score = len(failed) + layout.width * layout.height / FAILURE_AREA     # a text without a spot is worth some space
        if best is None or score < best[1]:
            best = (layout, score, {k: list(v) for k, v in growth.items()})
        # Growing that fixes no text is dropped after a few rounds instead of widening the diagram for nothing.
        stalled = 0 if fewest is None or len(failed) < fewest else stalled + 1
        fewest = len(failed) if fewest is None else min(fewest, len(failed))
        if stalled >= 3 or not failed or not _space_out(spec, grid, router, layout, runs_by_edge, failed, growth):
            break
    if best[0] is not layout:       # the last round was no better: draw the best one again
        for line in grid.lines:
            line.pitch, line.room, line.floor = TRACK, 0.0, 0.0
            if line.id in best[2]:
                line.pitch, line.room, line.floor = best[2][line.id]
        layout = _assemble_once(spec, grid, router, dict(size), loops, id_of)[0]
    return layout


def _space_out(spec: Spec, grid: Grid, router: Router, layout: Layout, runs_by_edge: dict[Edge, list[Run]], failed: list[Edge],
               growth: dict[int, list[float]]) -> bool:
    """Make room for the texts of ``failed`` wires on their longest horizontal stretch (or the longest one at all).
    Returns whether anything changed."""
    changed = False

    def bump(line: int, pitch: float = 0.0, room: float = 0.0, wider: float = 0.0, floor: float = 0.0) -> None:
        """Grow a line: ``wider`` adds to its current width (for a shortfall measured in the current geometry),
        ``floor`` gives the width it needs outright."""
        nonlocal changed
        g = growth.setdefault(line, [TRACK, 0.0, 0.0])
        new = [max(g[0], pitch), max(g[1], room), max(g[2], grid.lines[line].width() + wider if wider else 0.0, floor)]
        if new != g:
            growth[line] = new
            changed = True

    def grow(stretch, w: float, h: float) -> None:
        length, k, horizontal, p, q, stub = stretch
        line = runs[k].line
        if stub:
            along = w if horizontal else h
        elif horizontal:
            bump(line, pitch=h + 6, room=h + 6)
            along = w
        else:
            bump(line, room=w + 6)
            along = h
        deficit = along + 20 - length
        if deficit > 0:
            lo, hi = (min(p[0], q[0]), max(p[0], q[0])) if horizontal else (min(p[1], q[1]), max(p[1], q[1]))
            # Lines crossing the stretch: a line inside it adds its whole growth, one at its end only half.
            crossing = [ln for ln in grid.lines if (ln.axis == grid.lines[line].axis) == stub and ln.lo < hi - 1 and ln.hi > lo + 1]
            if crossing:
                best = max(crossing, key=lambda ln: min(ln.hi, hi) - max(ln.lo, lo))
                inside = lo <= best.lo and best.hi <= hi
                bump(best.id, wider=deficit if inside else 2 * deficit)

    for edge in failed:
        w, h = spec.tag_size[edge]
        cx, cy = layout.tags[edge]
        # Out of the diagram: widen the street along that side.
        for line, over in ((grid.vs[0], w / 2 - cx), (grid.vs[-1], cx + w / 2 - layout.width),
                           (grid.hs[0], h / 2 - cy), (grid.hs[-1], cy + h / 2 - layout.height)):
            if over > -2:
                bump(line.id, wider=over + 6)
        if edge in router.straight:
            # Between two aligned states: the channels between them must leave a clear stretch beside the lanes.
            (ra, ca), (rb, cb) = grid.cell_of[edge[0]], grid.cell_of[edge[1]]
            blk = grid.blocks[grid.home[edge[0]]]
            if ra == rb:
                lines, more = blk.vb[min(ca, cb) + 1:max(ca, cb) + 1], w + 6
                for side in (blk.hb[ra], blk.hb[ra + 1]):       # the text hangs beside the wire, below or above it
                    # The lanes sit in the middle of the line, so the text, hanging into it, needs room on each side of them.
                    lanes = 2 * side.margin + (side.tracks - 1) * side.pitch if side.tracks else 0.0
                    bump(side.id, floor=lanes + 2 * (h - NODE_R + 8) if side.tracks else h - NODE_R + 16)
            else:
                lines, more = blk.hb[min(ra, rb) + 1:max(ra, rb) + 1], h + 6
                for side in (blk.vb[ca], blk.vb[ca + 1]):       # the text lies beside the wire, across its column
                    bump(side.id, floor=w / 2 + NODE_R + 10)
            if lines:
                bump(max(lines, key=lambda ln: ln.base()).id, floor=max(lines, key=lambda ln: ln.base()).base() + more)
            continue
        runs = runs_by_edge.get(edge)
        if not runs or edge[0] == edge[1]:
            continue
        stretches = []                 # (length, run index, horizontal, from, to): wire between corners or module borders
        wire = layout.wires[edge]
        for index, (p, q) in enumerate(zip(wire, wire[1:])):
            horizontal = abs(p[1] - q[1]) < 1e-6
            if index in (0, len(wire) - 2) and len(wire) > 2:      # from a state to its first lane, or from the last lane
                k = 0 if index == 0 else len(runs) - 1
                far = q if index == 0 else p
                if (runs[k].axis == 0) != horizontal and abs(grid.track_coord(runs[k].line, runs[k].track) - far[0 if horizontal else 1]) < 0.5:
                    stretches.append((abs(q[0] - p[0]) + abs(q[1] - p[1]), k, horizontal, p, q, True))
                    continue
            for k, run in enumerate(runs):
                if (run.axis == 0) == horizontal and abs(grid.track_coord(run.line, run.track) - (p[1] if horizontal else p[0])) < 0.5:
                    a, b = (p[0], q[0]) if horizontal else (p[1], q[1])
                    cuts = [a, b]
                    for _, x0, y0, x1, y1, _, _ in layout.boxes:
                        across = p[1] if horizontal else p[0]
                        if (y0 < across < y1) if horizontal else (x0 < across < x1):
                            cuts += [c for c in ((x0, x1) if horizontal else (y0, y1)) if min(a, b) < c < max(a, b)]
                    cuts.sort()
                    for lo, hi in zip(cuts, cuts[1:]):
                        # Tags keep clear of borders on both sides of a crossing, so only its stretch counts.
                        end = (lo, p[1]) if horizontal else (p[0], lo)
                        stretches.append((hi - lo, k, horizontal, end, (hi, p[1]) if horizontal else (p[0], hi), False))
                    break
        if not stretches:
            continue
        def shared(stretch) -> bool:
            """Whether another wire runs along it (wires into one state may share their last lane)."""
            _, _, horizontal, p, q, _ = stretch
            for other, points in layout.wires.items():
                if other == edge:
                    continue
                for a, b in zip(points, points[1:]):
                    if horizontal and abs(a[1] - p[1]) < 1 and abs(b[1] - p[1]) < 1 and min(a[0], b[0]) < max(p[0], q[0]) - 1 and max(a[0], b[0]) > min(p[0], q[0]) + 1:
                        return True
                    if not horizontal and abs(a[0] - p[0]) < 1 and abs(b[0] - p[0]) < 1 and min(a[1], b[1]) < max(p[1], q[1]) - 1 and max(a[1], b[1]) > min(p[1], q[1]) + 1:
                        return True
            return False
        # Unshared stretches first, horizontal ones, long ones; the next one when a stretch has nothing left to grow.
        for stretch in sorted(stretches, key=lambda s: (shared(s), not s[2], -s[0])):
            before = changed
            changed = False
            grow(stretch, w, h)
            if changed:
                changed = True
                break
            changed = before
        else:
            # Nothing left to grow for its own stretches: spread every lane it uses a little further.
            for run in runs:
                g = growth.get(run.line, [TRACK, 0.0, 0.0])
                if g[0] < h + 8:
                    bump(run.line, pitch=g[0] + 6, room=g[1] + 6)
    return changed


def _assemble_once(spec: Spec, grid: Grid, router: Router, size, loops, id_of):
    for line in grid.lines:
        line.extra = 0.0
    # Lanes inside blocks first: they fix each block's geometry, and with it the order of everything along the
    # streets, which get their lanes last.
    runs_by_edge = _runs(grid, router)
    every = [run for runs in runs_by_edge.values() for run in runs]
    inner = [run for run in every if grid.lines[run.line].block >= 0]
    streets = [run for run in every if grid.lines[run.line].block < 0]
    for line in grid.lines:
        line.tracks = 0
    _measure(grid, inner)
    _assign_tracks(grid, inner, id_of)
    if spec.tag_beside:
        for edge in router.straight:
            (ra, ca), (rb, cb) = grid.cell_of[edge[0]], grid.cell_of[edge[1]]
            blk = grid.blocks[grid.home[edge[0]]]
            w, h = spec.tag_size[edge]
            if ra == rb:
                lo, hi = sorted((ca, cb))
                lines = blk.vb[lo + 1:hi + 1]
                need = w + 16
            else:
                lo, hi = sorted((ra, rb))
                lines = blk.hb[lo + 1:hi + 1]
                need = h + 14
            gap = need - sum(ln.width() for ln in lines)
            if gap > 0:
                lines[0].extra += gap
    # Wire ends per node side.
    ends: dict[tuple[str, int], list] = defaultdict(list)
    for edge, path in router.paths.items():
        runs = runs_by_edge[edge]
        a, b = edge
        start_dir, end_dir = path.dirs[0], path.dirs[-1]
        ends[(a, path.start_side)].append(("start", edge, runs[0], start_dir in (UP, LEFT)))
        ends[(b, path.end_side)].append(("end", edge, runs[-1], end_dir in (DOWN, RIGHT)))
    for edge in router.straight:
        (ra, ca), (rb, cb) = grid.cell_of[edge[0]], grid.cell_of[edge[1]]
        if ra == rb:
            sa, sb = (RIGHT, LEFT) if ca < cb else (LEFT, RIGHT)
        else:
            sa, sb = (DOWN, UP) if ra < rb else (UP, DOWN)
        ends[(edge[0], sa)].append(("start", edge, None, False))
        ends[(edge[1], sb)].append(("end", edge, None, False))
    start_side = LEFT
    if spec.start in grid.cell_of:
        busy = {side for (state, side) in ends if state == spec.start}
        if LEFT in busy:
            start_side = next((s for s in (UP, DOWN) if s not in busy and not (s == UP and spec.start in loops)), LEFT)
        ends[(spec.start, start_side)].append(("start", ("", ""), None, False))

    # Wire ends on one side of a state are WIRE_GAP apart; wires into the state along the same lane share their end.
    offsets = _attach_offsets(ends, router, runs_by_edge, id_of)
    reach: dict[tuple[str, int], float] = defaultdict(float)
    for (role, edge), (state, side, offset) in offsets.items():
        reach[(state, side)] = max(reach[(state, side)], abs(offset))
    for (state, side), need in reach.items():
        rw, rh = size[state]
        if state in spec.rect:
            if side in (LEFT, RIGHT):
                rh = max(rh, need + 5)
            else:
                rw = max(rw, need + 8)
            size[state] = (rw, rh)
        else:
            r = max(rw, need + 5)
            size[state] = (r, r)
    natural_size = dict(size)
    for shape in grid.least.values():
        for state, rw, rh in shape.states:
            if state in size:
                size[state] = (max(size[state][0], rw), max(size[state][1], rh))
    grid.fit(size)
    grid.layout_axes()
    _measure(grid, streets)
    _assign_tracks(grid, streets, id_of)
    grid.layout_axes()
    natural = grid.shapes(natural_size)

    nodes = {}
    for s in grid.cell_of:
        x, y = grid.node_centre(s)
        nodes[s] = (x, y, size[s][0], size[s][1])

    def on_edge(state: str, side: int, offset: float) -> Point:
        cx, cy, rw, rh = nodes[state]
        if state in spec.rect:
            if side in (LEFT, RIGHT):
                offset = max(-rh + 5, min(rh - 5, offset))
                return (cx - rw if side == LEFT else cx + rw, cy + offset)
            offset = max(-rw + 8, min(rw - 8, offset))
            return (cx + offset, cy - rh if side == UP else cy + rh)
        offset = max(-rw + 0.5, min(rw - 0.5, offset))
        depth = math.sqrt(max(rw * rw - offset * offset, 0.0))
        if side == LEFT:
            return (cx - depth, cy + offset)
        if side == RIGHT:
            return (cx + depth, cy + offset)
        if side == UP:
            return (cx + offset, cy - depth)
        return (cx + offset, cy + depth)

    attach = {key: on_edge(state, side, offset) for key, (state, side, offset) in offsets.items()}

    wires: dict[Edge, list[Point]] = {}
    for edge in router.straight:
        wires[edge] = [attach[("start", edge)], attach[("end", edge)]]
    for edge, path in router.paths.items():
        runs = runs_by_edge[edge]
        start, end = attach[("start", edge)], attach[("end", edge)]
        coords = [grid.track_coord(run.line, run.track) for run in runs]
        pts = [start, (coords[0], start[1]) if runs[0].axis == 1 else (start[0], coords[0])]
        for k in range(len(runs) - 1):
            pts.append((coords[k], coords[k + 1]) if runs[k].axis == 1 else (coords[k + 1], coords[k]))
        pts.append((coords[-1], end[1]) if runs[-1].axis == 1 else (end[0], coords[-1]))
        pts.append(end)
        wires[edge] = _dedupe(pts)

    boxes = []
    for b in grid.boxed:
        x0, x1 = b.vb[0].lo, b.vb[-1].hi
        y0, y1 = b.hb[0].lo, b.hb[-1].hi
        boxes.append([b.name, x0, y0, x1, y1, (0.0, 0.0), b.label])

    start_line: list[Point] = []
    if spec.start in nodes:
        tip = attach[("start", ("", ""))]
        reach = START_PAD - 8
        away = {LEFT: (-reach, 0), UP: (0, -reach), DOWN: (0, reach)}[start_side]
        start_line = [(tip[0] + away[0], tip[1] + away[1]), tip]

    loop_paths: dict[str, list[Point]] = {}
    for s in loops:
        cx, cy, r, _ = nodes[s]
        left_angle, right_angle = math.radians(126), math.radians(54)
        a = (cx + r * math.cos(left_angle), cy - r * math.sin(left_angle))
        b = (cx + r * math.cos(right_angle), cy - r * math.sin(right_angle))
        out = (math.cos(right_angle), -math.sin(right_angle))
        height = LOOP_H
        b_end = (b[0] + out[0] * ARROW, b[1] + out[1] * ARROW)
        loop_paths[s] = [a, (a[0] - 0.9 * r, a[1] - height), (b_end[0] + 0.9 * r, b_end[1] - height), b_end, b]

    layout = Layout(grid.width, grid.height, nodes, [tuple(b) for b in boxes], wires, {}, loop_paths, start_line,
                    natural)
    failed = _place_labels_and_tags(spec, layout, grid, loops)
    return layout, runs_by_edge, failed


def _slots(items) -> tuple[list, list, list]:
    """Group the wire ends on one side of a state into attachment slots: (key, [(role, edge, run)]) split into
    those whose lane lies before the state's centre, straight wires, and those after it."""
    groups: dict[tuple, list] = {}
    where: dict[tuple, int] = {}
    for role, edge, run, toward_negative in items:
        if run is None:
            key, bucket = (role, edge), 1
        else:
            key = ("in", run.axis, run.line, run.track) if role == "end" else (role, edge)
            bucket = 0 if toward_negative else 2
        groups.setdefault(key, []).append((role, edge, run))
        where[key] = bucket
    buckets: tuple[list, list, list] = ([], [], [])
    for key, members in groups.items():
        buckets[where[key]].append((key, members))
    return buckets


def _attach_offsets(ends, router: Router, runs_by_edge: dict[Edge, list[Run]], id_of: dict[Edge, int]):
    """Where every wire end sits on its side of a state: (state, side, offset from the centre of that side).

    Slots on a side are WIRE_GAP apart, the lane nearest the state taking the outer slot so its wires do not cross.
    All wires of a side go to the same channel, so lane indices are enough to order them. Then whole sides shift:
    two stubs that pass each other in a channel (from states on both sides of it) must be WIRE_GAP apart, and
    both ends of a straight wire need the same offset."""
    slot_of: dict[tuple[str, Edge], tuple[tuple[str, int], tuple]] = {}
    base: dict[tuple[tuple[str, int], tuple], float] = {}
    for (state, side), items in ends.items():
        negative, middle, positive = _slots(items)
        near = (lambda run: run.track) if side in (DOWN, RIGHT) else (lambda run: -run.track)
        first = lambda slot: min(id_of.get(edge, -1) for _, edge, _ in slot[1])
        negative.sort(key=lambda slot: (near(slot[1][0][2]), first(slot)))
        positive.sort(key=lambda slot: (-near(slot[1][0][2]), first(slot)))
        middle.sort(key=first)
        order = negative + middle + positive
        centre = len(negative) + (len(middle) - 1) / 2 if middle else (len(order) - 1) / 2
        for k, (key, members) in enumerate(order):
            base[((state, side), key)] = (k - centre) * WIRE_GAP
            for role, edge, _ in members:
                slot_of[(role, edge)] = ((state, side), key)

    # Stubs meeting in a channel at the same spot: (run line, position) -> [(lean, track, slot)].
    meet: dict[tuple, list] = defaultdict(list)
    for edge, path in router.paths.items():
        runs = runs_by_edge[edge]
        for role, run, (position, lean) in (("start", runs[0], runs[0].stubs[0]), ("end", runs[-1], runs[-1].stubs[-1])):
            meet[(run.axis, run.line, position)].append((lean, run.track, slot_of[(role, edge)]))
    apart = []
    for stubs in meet.values():
        for lean, track, slot in stubs:
            for other_lean, other_track, other in stubs:
                if lean < 0 < other_lean and track > other_track:
                    apart.append((slot, other))
    level = [(slot_of[("start", edge)], slot_of[("end", edge)]) for edge in router.straight]
    shift: dict[tuple[str, int], float] = defaultdict(float)

    def at(slot):
        return base[slot] + shift[slot[0]]

    for _ in range(40):
        moved = False
        for a, b in apart:
            gap = at(a) - at(b)
            if abs(gap) < WIRE_GAP - 1e-6:
                step = (WIRE_GAP - abs(gap)) / 2 * (1 if gap > 0 else -1)
                shift[a[0]] += step
                shift[b[0]] -= step
                moved = True
        for a, b in level:
            gap = at(a) - at(b)
            if abs(gap) > 1e-6:
                shift[a[0]] -= gap / 2
                shift[b[0]] += gap / 2
                moved = True
        if not moved:
            break
    return {key: (slot[0][0], slot[0][1], at(slot)) for key, slot in slot_of.items()}


def _dedupe(points: list[Point]) -> list[Point]:
    out = [points[0]]
    for p in points[1:]:
        if abs(p[0] - out[-1][0]) > 1e-6 or abs(p[1] - out[-1][1]) > 1e-6:
            out.append(p)
    return out


# --------------------------------------------------------------------- labels, tags


class _Index:
    """Spatial hash of axis-aligned rectangles for quick overlap queries."""

    def __init__(self, cell: float = 40.0):
        self.cell = cell
        self.items: dict[tuple[int, int], list[tuple[float, float, float, float, object]]] = defaultdict(list)

    def _cells(self, x0, y0, x1, y1):
        c = self.cell
        for i in range(int(x0 // c), int(x1 // c) + 1):
            for j in range(int(y0 // c), int(y1 // c) + 1):
                yield (i, j)

    def add(self, x0, y0, x1, y1, owner):
        for key in self._cells(x0, y0, x1, y1):
            self.items[key].append((x0, y0, x1, y1, owner))

    def hits(self, x0, y0, x1, y1, ignore=None) -> list:
        found, seen = [], set()
        for key in self._cells(x0, y0, x1, y1):
            for item in self.items.get(key, ()):
                if id(item) in seen or item[4] == ignore:
                    continue
                seen.add(id(item))
                if item[0] < x1 and item[2] > x0 and item[1] < y1 and item[3] > y0:
                    found.append(item)
        return found


def _place_labels_and_tags(spec: Spec, layout: Layout, grid: Grid, loops: set[str]) -> list[Edge]:
    """Place group labels and transition tags; returns the wires (and loops) whose tag found no clear spot."""
    wires, nodes = layout.wires, layout.nodes
    segments = _Index()
    for edge, points in wires.items():
        for p, q in zip(points, points[1:]):
            segments.add(min(p[0], q[0]) - 0.8, min(p[1], q[1]) - 0.8, max(p[0], q[0]) + 0.8, max(p[1], q[1]) + 0.8, edge)
    if layout.start:
        p, q = layout.start
        segments.add(p[0] - 1, p[1] - 1, q[0] + 1, q[1] + 1, "start")
    solid = _Index()
    round_nodes = _Index()
    for s, (x, y, rw, rh) in nodes.items():
        round_nodes.add(x - rw, y - rh, x + rw, y + rh, s)

    def node_hits(x0, y0, x1, y1) -> int:
        count = 0
        for _, _, _, _, s in round_nodes.hits(x0, y0, x1, y1):
            if s in spec.rect:
                count += 1
                continue
            cx, cy, r, _ = nodes[s]
            dx = max(x0 - cx, 0, cx - x1)
            dy = max(y0 - cy, 0, cy - y1)
            if dx * dx + dy * dy < (r + 1) ** 2:
                count += 1
        return count
    for s, pts in layout.loops.items():
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        solid.add(min(xs), min(ys), max(xs), max(ys), ("loop", s))

    # A tag lies wholly inside a module box or wholly outside it, never over a border.
    for name, x0, y0, x1, y1, _, _ in layout.boxes:
        for rect in ((x0 - 3, y0 - 3, x1 + 3, y0 + 3), (x0 - 3, y1 - 3, x1 + 3, y1 + 3),
                     (x0 - 3, y0 - 3, x0 + 3, y1 + 3), (x1 - 3, y0 - 3, x1 + 3, y1 + 3)):
            solid.add(*rect, ("border", name))

    # Group labels: pick the left-most spot not crossed by a wire.
    boxes = []
    for name, x0, y0, x1, y1, _, lines in layout.boxes:
        width = max(text_width(line, 13) for line in lines) + 14
        height = len(lines) * LABEL_LINE
        top = y0 + 3
        spot = None
        x = x0 + 6
        while x + width <= x1 - 4:
            if not segments.hits(x, top, x + width, top + height):
                spot = x
                break
            x += 8
        if spot is None:
            spot = (x0 + x1) / 2 - width / 2
        boxes.append((name, x0, y0, x1, y1, (spot + width / 2, top + height / 2), lines))
        solid.add(spot, top, spot + width, top + height, ("label", name))
    layout.boxes = boxes

    # Self-loop tags first: they have exactly one sensible position.
    tags: dict[Edge, Point] = {}
    failed: list[Edge] = []
    taken = _Index()
    for s in loops:
        w, h = spec.tag_size[(s, s)]
        pts = layout.loops[s]
        top = (pts[0][1] + 3 * pts[1][1] + 3 * pts[2][1] + pts[3][1]) / 8     # true curve apex
        apex = ((pts[1][0] + pts[2][0]) / 2, top - h / 2 - 1)
        tags[(s, s)] = apex
        taken.add(apex[0] - w / 2, apex[1] - h / 2, apex[0] + w / 2, apex[1] + h / 2, (s, s))
        if solid.hits(apex[0] - w / 2, apex[1] - h / 2, apex[0] + w / 2, apex[1] + h / 2, ignore=("loop", s)) or \
                node_hits(apex[0] - w / 2, apex[1] - h / 2, apex[0] + w / 2, apex[1] + h / 2):
            failed.append((s, s))

    order = sorted((e for e in wires), key=lambda e: sum(abs(p[0] - q[0]) + abs(p[1] - q[1]) for p, q in zip(wires[e], wires[e][1:])))
    for edge in order:
        w, h = spec.tag_size[edge]
        points = wires[edge]
        candidates = []
        travelled = 0.0
        for k, (p, q) in enumerate(zip(points, points[1:])):
            length = abs(q[0] - p[0]) + abs(q[1] - p[1])
            horizontal = abs(q[1] - p[1]) < 1e-6
            ux, uy = ((q[0] - p[0]) / length, (q[1] - p[1]) / length) if length else (1, 0)
            along = (w if horizontal else h) / 2
            across = (h if horizontal else w) / 2
            lead = 5 if k == 0 else 7
            tail = (ARROW + 3) if k == len(points) - 2 else 7
            t = lead + along
            while t <= length - tail - along:
                cx, cy = p[0] + ux * t, p[1] + uy * t
                # A text sits beside its wire, never on it, as near the wire's start as it fits: the gap around
                # states keeps it clear of other wires, and the source state tells which transition it describes.
                cost = travelled + t + (0 if horizontal else 8)
                for side in (-1, 1):
                    ox, oy = (0, side * (across + 1.5)) if horizontal else (side * (across + 1.5), 0)
                    candidates.append((cost, cx + ox, cy + oy))
                t += 4
            travelled += length
        candidates.sort(key=lambda c: c[0])

        def conflicts(cx, cy, clear=0.0):
            box = (cx - w / 2 - 1.5, cy - h / 2 - 1.5, cx + w / 2 + 1.5, cy + h / 2 + 1.5)
            count = 0
            # Texts touching each other is worse than being close; a text over a wire is worse than either.
            count += 40 * len(taken.hits(*box)) + 10 * len(taken.hits(box[0] - TEXT_GAP, box[1] - TEXT_GAP, box[2] + TEXT_GAP, box[3] + TEXT_GAP))
            count += 40 * len(solid.hits(*box)) + 40 * node_hits(*box)
            # Other wires keep their distance, so the text cannot be taken for theirs.
            count += 40 * len(segments.hits(box[0] - clear, box[1] - clear, box[2] + clear, box[3] + clear, ignore=edge))
            if box[0] < 0 or box[1] < 0 or box[2] > layout.width or box[3] > layout.height:
                count += 4
            return count

        chosen = None
        for clear in (7.0, 0.0):
            for _, cx, cy in candidates:
                if conflicts(cx, cy, clear) == 0:
                    chosen = (cx, cy)
                    break
            if chosen:
                break
        if chosen is None and candidates:
            chosen = min(((conflicts(cx, cy) + 0.01 * d, (cx, cy)) for d, cx, cy in candidates))[1]
        if chosen is None:
            p, q = points[0], points[-1]
            chosen = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
        tags[edge] = chosen
        if conflicts(*chosen):
            failed.append(edge)
        taken.add(chosen[0] - w / 2, chosen[1] - h / 2, chosen[0] + w / 2, chosen[1] + h / 2, edge)
    layout.tags = tags
    return failed
