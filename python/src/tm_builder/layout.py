"""Grid layout with bundled orthogonal routing for state diagrams.

The pipeline is deterministic and pure Python:

1. Group boxes ("blocks") are packed on a coarse grid whose shape stays roughly
   screen-like; strongly linked blocks end up close together.
2. Inside each block, states are assigned to grid cells so linked states are
   neighbours (chains and rings fold into compact shapes).
3. The cell grid is wrapped by *channels*: lanes between rows and columns.
   Every transition is routed along channels with right angles. Transitions
   that share a source or a target may share a lane (a bundle).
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
TRACK = 9.0          # distance between parallel wires
BAND_MARGIN = 10.0    # free space on both sides of the wires of a channel
CHAN_MIN = 58.0      # channel between two cells: room for arrows and tags
GAP_MIN = 36.0       # channel between two group boxes
IN_MIN = 34.0        # channel just inside a group box
NODE_R = 23.0
ATTACH = 6.5         # spacing of wires leaving one side of a state
START_PAD = 38.0     # space left of the start state
LOOP_H = 34.0        # self-loop height
ARROW = 7.0          # arrowhead length used by the DOT writer
LABEL_LINE = 15.0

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
    states: list[str]
    start: str
    accept: set[str]
    groups: list[tuple[str, list[str]]]
    edges: list[Edge]                           # distinct (source, target) pairs
    tag_size: dict[Edge, tuple[float, float]]
    tag_beside: bool = False                    # place tags next to wires instead of on them


@dataclass
class Layout:
    width: float
    height: float
    nodes: dict[str, tuple[float, float, float]]                   # centre x, y and radius
    boxes: list[tuple[str, float, float, float, float, Point, list[str]]]   # name, bbox, label centre, label lines
    wires: dict[Edge, list[Point]]
    tags: dict[Edge, Point]
    loops: dict[str, list[Point]]
    start: list[Point]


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
    origin: tuple[int, int] = (0, 0)       # first cell (row, column) in the global grid
    cells: dict[str, tuple[int, int]] = field(default_factory=dict)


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


def _flow_order(spec: Spec, home: dict[str, int], count: int) -> list[int]:
    adjacent = defaultdict(list)
    for a, b in spec.edges:
        if a != b:
            adjacent[a].append(b)
    order: list[int] = []
    seen = {spec.start}
    queue: deque[str] = deque([spec.start])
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
    candidates = [_shapes(len(b.members)) for b in blocks]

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
                  rng: random.Random, seed: list[str], pull: tuple[float, float] | None, start: str) -> None:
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

    iterations = min(40000, 350 * n + 500) if n > 1 else 0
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


# ---------------------------------------------------------------------------- lattice


@dataclass
class Line:
    axis: int            # 0 horizontal line (y), 1 vertical line (x)
    kind: str            # chan, gap, in
    boundary: int
    pad: float = 0.0     # reserved on the outer side for group labels
    extra: float = 0.0   # additional minimum width, e.g. for text labels
    id: int = 0
    tracks: int = 0
    lo: float = 0.0
    hi: float = 0.0

    @property
    def mid(self) -> float:
        return (self.lo + self.hi) / 2

    @property
    def minimum(self) -> float:
        return {"chan": CHAN_MIN, "gap": GAP_MIN, "in": IN_MIN}[self.kind] + self.pad + self.extra

    def width(self) -> float:
        if not self.tracks:
            return self.minimum
        return max(self.minimum, 2 * BAND_MARGIN + self.tracks * TRACK + self.pad)


@dataclass
class Path:
    verts: list[tuple[int, int]]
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
    lo: float
    hi: float
    track: int = 0


def compatible(a: Edge, b: Edge) -> bool:
    """Wires that share a source (fan-out) or a target (fan-in) may overlap."""
    return a != b and (a[0] == b[0] or a[1] == b[1])


class Grid:
    """Cells, channel lines and the segment graph used for routing."""

    def __init__(self, spec: Spec, blocks: list[Block], total_rows: int, total_cols: int,
                 cell_of: dict[str, tuple[int, int]], loops: set[str], radius: dict[str, float]):
        self.spec, self.blocks = spec, blocks
        self.loop_states = loops
        self.boxed = [b for b in blocks if b.boxed]
        self.cell_of = cell_of
        self.occupied = {cell: s for s, cell in cell_of.items()}
        self.rows, self.cols = total_rows, total_cols
        self.hb, self.hlines = self._lines(0, total_rows)
        self.vb, self.vlines = self._lines(1, total_cols)
        self.hn, self.vn = len(self.hlines), len(self.vlines)
        self.row_r = [NODE_R] * total_rows
        self.col_r = [NODE_R] * total_cols
        self.row_pad = [0.0] * total_rows
        self.col_pad = [0.0] * total_cols
        for s, (r, c) in cell_of.items():
            self.row_r[r] = max(self.row_r[r], radius[s])
            self.col_r[c] = max(self.col_r[c], radius[s])
            if s in loops:
                self.row_pad[r] = max(self.row_pad[r], 0.8 * LOOP_H + spec.tag_size[(s, s)][1] + 12)
            if s == spec.start:
                self.col_pad[c] = START_PAD
        self.layout_axes()          # nominal geometry, used for segment costs
        self.hseg_count = self.hn * (self.vn - 1)
        # Vertex ownership by boxes.
        self.owner = [[-1] * self.vn for _ in range(self.hn)]
        self.box_lines: dict[int, tuple[int, int, int, int]] = {}
        for b in self.boxed:
            top, bottom = self.hb[b.origin[0]][-1], self.hb[b.origin[0] + b.shape[0]][0]
            left, right = self.vb[b.origin[1]][-1], self.vb[b.origin[1] + b.shape[1]][0]
            self.box_lines[b.index] = (top.id, bottom.id, left.id, right.id)
            for i in range(top.id, bottom.id + 1):
                for j in range(left.id, right.id + 1):
                    self.owner[i][j] = b.index
        self.cell_block = {}
        for b in blocks:
            for r in range(b.origin[0], b.origin[0] + b.shape[0]):
                for c in range(b.origin[1], b.origin[1] + b.shape[1]):
                    self.cell_block[(r, c)] = b.index

    # -- lines ----------------------------------------------------------------------
    def _lines(self, axis: int, total: int):
        groups = []
        for k in range(total + 1):
            index = axis
            tops = [b for b in self.boxed if b.origin[index] == k]
            bottoms = [b for b in self.boxed if b.origin[index] + b.shape[index] == k]
            group = []
            if bottoms:
                group.append(Line(axis, "in", k))
            if k in (0, total) or tops or bottoms:
                group.append(Line(axis, "gap", k))
            if tops:
                pad = max(len(b.label) * LABEL_LINE + 8 for b in tops) if axis == 0 else 0.0
                group.append(Line(axis, "in", k, pad=pad))
            if not group:
                group.append(Line(axis, "chan", k))
            groups.append(group)
        flat = [line for group in groups for line in group]
        for i, line in enumerate(flat):
            line.id = i
        return groups, flat

    def layout_axes(self):
        """Assign coordinates from the current track counts."""
        def place(by_boundary, sizes):
            at, spans = 0.0, []
            for k, group in enumerate(by_boundary):
                for line in group:
                    line.lo, line.hi = at, at + line.width()
                    at = line.hi
                if k < len(sizes):
                    spans.append((at, at + sizes[k]))
                    at += sizes[k]
            return spans, at
        row_sizes = [2 * self.row_r[r] + self.row_pad[r] for r in range(self.rows)]
        col_sizes = [2 * self.col_r[c] + self.col_pad[c] for c in range(self.cols)]
        self.row_span, self.height = place(self.hb, row_sizes)
        self.col_span, self.width = place(self.vb, col_sizes)
        self.hpos = [line.mid for line in self.hlines]
        self.vpos = [line.mid for line in self.vlines]

    def track_coord(self, axis: int, line: int, track: int) -> float:
        ln = (self.hlines if axis == 0 else self.vlines)[line]
        lo = ln.lo + ln.pad
        return lo + (ln.hi - lo - ln.tracks * TRACK) / 2 + (track + 0.5) * TRACK

    # -- segments -------------------------------------------------------------------
    def hseg(self, i: int, j: int) -> int:
        return i * (self.vn - 1) + j

    def vseg(self, j: int, i: int) -> int:
        return self.hseg_count + j * (self.hn - 1) + i

    def seg_length(self, seg: int) -> float:
        if seg < self.hseg_count:
            j = seg % (self.vn - 1)
            return abs(self.vpos[j + 1] - self.vpos[j]) / 10
        i = (seg - self.hseg_count) % (self.hn - 1)
        return abs(self.hpos[i + 1] - self.hpos[i]) / 10

    def endpoints(self, seg: int):
        if seg < self.hseg_count:
            i, j = divmod(seg, self.vn - 1)
            return (i, j), (i, j + 1), True
        j, i = divmod(seg - self.hseg_count, self.hn - 1)
        return (i, j), (i + 1, j), False

    def move(self, i: int, j: int, d: int):
        di, dj = STEP[d]
        ni, nj = i + di, j + dj
        if not (0 <= ni < self.hn and 0 <= nj < self.vn):
            return None
        if d == RIGHT:
            seg = self.hseg(i, j)
        elif d == LEFT:
            seg = self.hseg(i, j - 1)
        elif d == DOWN:
            seg = self.vseg(j, i)
        else:
            seg = self.vseg(j, i - 1)
        return ni, nj, seg

    def ports(self, state: str, loops: set[str]) -> dict[int, int]:
        r, c = self.cell_of[state]
        top, bottom = self.hb[r][-1], self.hb[r + 1][0]
        left, right = self.vb[c][-1], self.vb[c + 1][0]
        result = {
            UP: self.hseg(top.id, left.id),
            DOWN: self.hseg(bottom.id, left.id),
            LEFT: self.vseg(left.id, top.id),
            RIGHT: self.vseg(right.id, top.id),
        }
        if state in loops:
            del result[UP]
        return result

    # -- straight connections ---------------------------------------------------------
    def straight_cells(self, a: str, b: str) -> list[tuple[int, int]] | None:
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
        ours = {self.cell_block[self.cell_of[a]], self.cell_block[self.cell_of[b]]}
        for cell in between:
            if cell in self.occupied:
                return None
            block = self.cell_block.get(cell)
            if block is not None and block not in ours and self.blocks[block].boxed:
                return None
        return between

    def straight_crossings(self, a: str, b: str) -> list[int]:
        """Segments crossed by a straight wire between two aligned cells."""
        (ra, ca), (rb, cb) = self.cell_of[a], self.cell_of[b]
        crossed = []
        if ra == rb:
            lo, hi = sorted((ca, cb))
            line = self.hb[ra][-1].id
            for j in range(self.vb[lo + 1][0].id, self.vb[hi][-1].id + 1):
                crossed.append(self.vseg(j, line))
        else:
            lo, hi = sorted((ra, rb))
            line = self.vb[ca][-1].id
            for i in range(self.hb[lo + 1][0].id, self.hb[hi][-1].id + 1):
                crossed.append(self.hseg(i, line))
        return crossed


class Router:
    def __init__(self, grid: Grid, loops: set[str], id_of: dict[Edge, int], home: dict[str, int]):
        self.grid, self.loops, self.id_of, self.home = grid, loops, id_of, home
        self.edge_of = {n: e for e, n in id_of.items()}
        self.use: dict[int, dict[int, int]] = defaultdict(dict)    # segment -> {edge id: direction sign}
        self.cross_seg: dict[int, int] = defaultdict(int)
        self.through: dict[tuple, int] = defaultdict(int)
        self.load: dict[tuple, int] = defaultdict(int)
        self.port_cache = {s: grid.ports(s, loops) for s in grid.cell_of}
        self.paths: dict[Edge, Path] = {}
        self.straight: dict[Edge, list[int]] = {}

    def zone_cost(self, edge: Edge, i: int, j: int) -> float:
        own = self.grid.owner[i][j]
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
            (i1, j1), (i2, j2), horizontal = g.endpoints(seg)
            half = g.seg_length(seg) / 2
            base = half + BEND_STUB + PORT_LOAD * self.load[(a, side)]
            for (vi, vj), d in (((i2, j2), RIGHT if horizontal else DOWN), ((i1, j1), LEFT if horizontal else UP)):
                cost = base + self.zone_cost(edge, vi, vj)
                key = (vi, vj, d)
                if cost < best.get(key, math.inf):
                    best[key] = cost
                    parent[key] = (side, seg)
                    counter += 1
                    heapq.heappush(heap, (cost, counter, key))
        finish: tuple[float, object] = (math.inf, None)
        while heap:
            cost, _, key = heapq.heappop(heap)
            if cost >= finish[0]:
                break
            if cost > best.get(key, math.inf):
                continue
            i, j, d = key
            for nd in (d, (d + 1) % 4, (d + 3) % 4):
                step = g.move(i, j, nd)
                if step is None:
                    continue
                ni, nj, seg = step
                sign = 1 if nd in (RIGHT, DOWN) else -1
                turn = 0.0
                if nd != d:
                    turn = BEND
                else:
                    other = "v" if d in (LEFT, RIGHT) else "h"
                    turn = CROSS * self.through[((i, j), other)]
                seg_cost = self.usage_cost(edge, seg, sign)
                if seg in targets:
                    side = targets[seg]
                    total = cost + turn + seg_cost / 2 + BEND_STUB + PORT_LOAD * self.load[(b, side)]
                    if total < finish[0]:
                        finish = (total, (key, nd, seg, side))
                total = cost + turn + seg_cost + self.zone_cost(edge, ni, nj)
                nkey = (ni, nj, nd)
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
        while not (len(parent[node]) == 2 and isinstance(parent[node][0], int)):
            chain.append(node)
            node = parent[node]
        chain.append(node)
        start_side, start_seg = parent[node]
        chain.reverse()
        verts = [(k[0], k[1]) for k in chain]
        dirs = [k[2] for k in chain] + [nd]
        return Path(verts, dirs, start_seg, end_seg, start_side, end_side, total)

    def _segments(self, path: Path):
        yield path.start_seg, path.dirs[0]
        for k in range(len(path.verts) - 1):
            i, j = path.verts[k]
            yield self.grid.move(i, j, path.dirs[k + 1])[2], path.dirs[k + 1]
        yield path.end_seg, path.dirs[-1]

    def add(self, edge: Edge, path: Path, amount: int = 1):
        me = self.id_of[edge]
        self.load[(edge[0], path.start_side)] += amount
        self.load[(edge[1], path.end_side)] += amount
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
            (ra, ca), (rb, cb) = g.cell_of[e[0]], g.cell_of[e[1]]
            return abs(ra - rb) + abs(ca - cb)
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


def build_layout(spec: Spec) -> Layout:
    rng = random.Random(11)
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
    loops = {a for a, b in edges if a == b}
    degree: dict[str, int] = defaultdict(int)
    for a, b in edges:
        if a != b:
            degree[a] += 1
            degree[b] += 1
    radius = {}
    for s in states:
        r = max(NODE_R, text_width(s) / 2 + 7, ATTACH * math.ceil((degree[s] + 1) / 3) / 2 + 5)
        radius[s] = r + (3 if s in spec.accept else 0)

    cell_w, cell_h = 112.0, 104.0
    weights: dict[tuple[int, int], int] = defaultdict(int)
    for a, b in edges:
        if home[a] != home[b]:
            weights[(min(home[a], home[b]), max(home[a], home[b]))] += 1
    row_h, col_w, where = _plan_blocks(blocks, weights, _flow_order(spec, home, len(blocks)), cell_w, cell_h, 100.0)
    row_start = [sum(row_h[:i]) for i in range(len(row_h))]
    col_start = [sum(col_w[:i]) for i in range(len(col_w))]
    for b in blocks:
        r, c = where[b.index]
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

    # Cell assignment, refined while looking at where the other blocks ended up.
    internal: dict[str, list[str]] = {s: [] for s in states}
    external: dict[str, list[str]] = {s: [] for s in states}
    for a, b in edges:
        if a != b:
            target = internal if home[a] == home[b] else external
            target[a].append(b)
            target[b].append(a)
    where_cell: dict[str, tuple[float, float]] = {}
    for b in blocks:
        centre = (b.origin[0] + (b.shape[0] - 1) / 2, b.origin[1] + (b.shape[1] - 1) / 2)
        for s in b.members:
            where_cell[s] = centre
    start_block = blocks[home[spec.start]]
    for _ in range(3):
        for b in blocks:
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
            ext = {s: [where_cell[o] for o in external[s]] for s in b.members}
            _assign_cells(b, {s: internal[s] for s in b.members}, ext, rng, seed,
                          (-1.5, -1.5) if b is start_block else None, spec.start)
            where_cell.update(b.cells)
    cell_of = {s: (int(c[0]), int(c[1])) for s, c in where_cell.items()}

    grid = Grid(spec, blocks, sum(row_h), sum(col_w), cell_of, loops, radius)
    router = Router(grid, loops, id_of, home)
    router.route_all()
    return _assemble(spec, grid, router, radius, loops, id_of)


# ------------------------------------------------------------------------ geometry


def _runs(grid: Grid, router: Router) -> dict[Edge, list[Run]]:
    result = {}
    for edge, path in router.paths.items():
        moves = []
        for k, (seg, d) in enumerate(router._segments(path)):
            moves.append((seg, d, k == 0, k == len(path.dirs) - 1))
        runs: list[Run] = []
        for seg, d, first, last in moves:
            if seg < grid.hseg_count:
                i, j = divmod(seg, grid.vn - 1)
                line, axis, a, b = i, 0, j, j + 1
            else:
                j, i = divmod(seg - grid.hseg_count, grid.hn - 1)
                line, axis, a, b = j, 1, i, i + 1
            begin, end = (a, b) if d in (RIGHT, DOWN) else (b, a)
            if first:
                begin = (a + b) / 2
            if last:
                end = (a + b) / 2
            if runs and runs[-1].axis == axis and runs[-1].line == line:
                run = runs[-1]
                run.lo, run.hi = min(run.lo, begin, end), max(run.hi, begin, end)
            else:
                runs.append(Run(edge, axis, line, min(begin, end), max(begin, end)))
        result[edge] = runs
    return result


def _assign_tracks(grid: Grid, runs_by_edge: dict[Edge, list[Run]], id_of: dict[Edge, int]) -> None:
    by_line: dict[tuple[int, int], list[Run]] = defaultdict(list)
    for runs in runs_by_edge.values():
        for run in runs:
            by_line[(run.axis, run.line)].append(run)
    for line in grid.hlines + grid.vlines:
        line.tracks = 0
    for (axis, index), runs in by_line.items():
        runs.sort(key=lambda r: (r.lo, -r.hi, id_of[r.edge]))
        tracks: list[list[Run]] = []
        for run in runs:
            for t, members in enumerate(tracks):
                if all(m.hi < run.lo or m.lo > run.hi or compatible(m.edge, run.edge) for m in members):
                    members.append(run)
                    run.track = t
                    break
            else:
                tracks.append([run])
                run.track = len(tracks) - 1
        (grid.hlines if axis == 0 else grid.vlines)[index].tracks = len(tracks)


def _assemble(spec: Spec, grid: Grid, router: Router, radius, loops, id_of) -> Layout:
    runs_by_edge = _runs(grid, router)
    _assign_tracks(grid, runs_by_edge, id_of)
    if spec.tag_beside:
        for edge in router.straight:
            (ra, ca), (rb, cb) = grid.cell_of[edge[0]], grid.cell_of[edge[1]]
            w, h = spec.tag_size[edge]
            if ra == rb:
                lo, hi = sorted((ca, cb))
                lines = [ln for k in range(lo + 1, hi + 1) for ln in grid.vb[k]]
                need = w + 16
            else:
                lo, hi = sorted((ra, rb))
                lines = [ln for k in range(lo + 1, hi + 1) for ln in grid.hb[k]]
                need = h + 14
            gap = need - sum(ln.width() for ln in lines)
            if gap > 0:
                lines[0].extra += gap
    grid.layout_axes()

    nodes = {}
    for s, (r, c) in grid.cell_of.items():
        x = grid.col_span[c][0] + grid.col_pad[c] + grid.col_r[c]
        y = grid.row_span[r][0] + grid.row_pad[r] + grid.row_r[r]
        nodes[s] = (x, y, radius[s])

    def on_circle(state: str, side: int, offset: float) -> Point:
        cx, cy, r = nodes[state]
        offset = max(-r + 0.5, min(r - 0.5, offset))
        depth = math.sqrt(max(r * r - offset * offset, 0.0))
        if side == LEFT:
            return (cx - depth, cy + offset)
        if side == RIGHT:
            return (cx + depth, cy + offset)
        if side == UP:
            return (cx + offset, cy - depth)
        return (cx + offset, cy + depth)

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
    if spec.start in nodes:
        busy = {side for (state, side) in ends if state == spec.start}
        if LEFT in busy:
            start_side = next((s for s in (UP, DOWN) if s not in busy and not (s == UP and spec.start in loops)), LEFT)
        ends[(spec.start, start_side)].append(("start", ("", ""), None, False))

    attach: dict[tuple[str, Edge], Point] = {}
    for (state, side), items in ends.items():
        cx, cy, r = nodes[state]
        negative, middle, positive = [], [], []
        for role, edge, run, toward_negative in items:
            if run is None:
                middle.append((id_of.get(edge, -1), role, edge))
                continue
            coord = grid.track_coord(run.axis, run.line, run.track)
            closeness = abs(coord - (cy if run.axis == 0 else cx))
            (negative if toward_negative else positive).append((closeness, role, edge))
        negative.sort(key=lambda t: (t[0], id_of.get(t[2], -1)))
        positive.sort(key=lambda t: (-t[0], id_of.get(t[2], -1)))
        middle.sort()
        order = [(e, role) for _, role, e in negative] + [(e, role) for _, role, e in middle] + [(e, role) for _, role, e in positive]
        centre = len(negative) + (len(middle) - 1) / 2 if middle else (len(order) - 1) / 2
        extent = max(centre, len(order) - 1 - centre, 0.5)
        spacing = min(ATTACH, 0.78 * r / extent)
        for k, (edge, role) in enumerate(order):
            attach[(role, edge)] = on_circle(state, side, (k - centre) * spacing)

    wires: dict[Edge, list[Point]] = {}
    for edge in router.straight:
        wires[edge] = [attach[("start", edge)], attach[("end", edge)]]
    for edge, path in router.paths.items():
        runs = runs_by_edge[edge]
        start, end = attach[("start", edge)], attach[("end", edge)]
        coords = [grid.track_coord(run.axis, run.line, run.track) for run in runs]
        pts = [start, (coords[0], start[1]) if runs[0].axis == 1 else (start[0], coords[0])]
        for k in range(len(runs) - 1):
            pts.append((coords[k], coords[k + 1]) if runs[k].axis == 1 else (coords[k + 1], coords[k]))
        pts.append((coords[-1], end[1]) if runs[-1].axis == 1 else (end[0], coords[-1]))
        pts.append(end)
        wires[edge] = _dedupe(pts)

    boxes = []
    for b in grid.boxed:
        top, bottom, left, right = grid.box_lines[b.index]
        x0, x1 = grid.vlines[left].lo, grid.vlines[right].hi
        y0, y1 = grid.hlines[top].lo, grid.hlines[bottom].hi
        boxes.append([b.name, x0, y0, x1, y1, (0.0, 0.0), b.label])

    start_line: list[Point] = []
    if spec.start in nodes:
        tip = attach[("start", ("", ""))]
        reach = START_PAD - 8
        away = {LEFT: (-reach, 0), UP: (0, -reach), DOWN: (0, reach)}[start_side]
        start_line = [(tip[0] + away[0], tip[1] + away[1]), tip]

    loop_paths: dict[str, list[Point]] = {}
    for s in loops:
        cx, cy, r = nodes[s]
        left_angle, right_angle = math.radians(126), math.radians(54)
        a = (cx + r * math.cos(left_angle), cy - r * math.sin(left_angle))
        b = (cx + r * math.cos(right_angle), cy - r * math.sin(right_angle))
        out = (math.cos(right_angle), -math.sin(right_angle))
        height = LOOP_H
        b_end = (b[0] + out[0] * ARROW, b[1] + out[1] * ARROW)
        loop_paths[s] = [a, (a[0] - 0.9 * r, a[1] - height), (b_end[0] + 0.9 * r, b_end[1] - height), b_end, b]

    layout = Layout(grid.width, grid.height, nodes, [tuple(b) for b in boxes], wires, {}, loop_paths, start_line)
    _place_labels_and_tags(spec, layout, grid, loops)
    return layout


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


def _place_labels_and_tags(spec: Spec, layout: Layout, grid: Grid, loops: set[str]) -> None:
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
    for s, (x, y, r) in nodes.items():
        round_nodes.add(x - r, y - r, x + r, y + r, s)

    def node_hits(x0, y0, x1, y1) -> int:
        count = 0
        for _, _, _, _, s in round_nodes.hits(x0, y0, x1, y1):
            cx, cy, r = nodes[s]
            dx = max(x0 - cx, 0, cx - x1)
            dy = max(y0 - cy, 0, cy - y1)
            if dx * dx + dy * dy < (r + 1) ** 2:
                count += 1
        return count
    for s, pts in layout.loops.items():
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        solid.add(min(xs), min(ys), max(xs), max(ys), ("loop", s))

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
    taken = _Index()
    for s in loops:
        w, h = spec.tag_size[(s, s)]
        pts = layout.loops[s]
        top = (pts[0][1] + 3 * pts[1][1] + 3 * pts[2][1] + pts[3][1]) / 8     # true curve apex
        apex = ((pts[1][0] + pts[2][0]) / 2, top - h / 2 - 1)
        tags[(s, s)] = apex
        taken.add(apex[0] - w / 2, apex[1] - h / 2, apex[0] + w / 2, apex[1] + h / 2, (s, s))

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
                if spec.tag_beside:
                    for side in (-1, 1):
                        ox, oy = (0, side * (across + 3)) if horizontal else (side * (across + 3), 0)
                        candidates.append((travelled + t + 25, cx + ox, cy + oy))
                else:
                    candidates.append((travelled + t, cx, cy))
                    for side in (-1, 1):
                        ox, oy = (0, side * (across + 3)) if horizontal else (side * (across + 3), 0)
                        candidates.append((travelled + t + 60, cx + ox, cy + oy))
                t += 5
            travelled += length
        candidates.sort(key=lambda c: c[0])

        def conflicts(cx, cy, strict=True):
            box = (cx - w / 2 - 1.5, cy - h / 2 - 1.5, cx + w / 2 + 1.5, cy + h / 2 + 1.5)
            count = 0
            count += 40 * len(taken.hits(*box))
            count += 40 * len(solid.hits(*box)) + 40 * node_hits(*box)
            count += 8 * len(segments.hits(*box, ignore=edge))
            return count

        chosen = None
        for _, cx, cy in candidates:
            if conflicts(cx, cy) == 0:
                chosen = (cx, cy)
                break
        if chosen is None and candidates:
            chosen = min(((conflicts(cx, cy) + 0.01 * d, (cx, cy)) for d, cx, cy in candidates))[1]
        if chosen is None:
            p, q = points[0], points[-1]
            chosen = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
        tags[edge] = chosen
        taken.add(chosen[0] - w / 2, chosen[1] - h / 2, chosen[0] + w / 2, chosen[1] + h / 2, edge)
    layout.tags = tags
