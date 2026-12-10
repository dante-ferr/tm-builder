/** Move a freshly rendered diagram from where the previous one was drawn. */
import type {Machine, MachineDefinition} from './types';

export interface Point {x: number; y: number}
export interface Transition {
  /** Run `measure` against the final positions, even while still animating. */
  atEnd(measure: () => void): void;
  stop(): void;
}
const DURATION = 450;
const SAMPLES = 24;
const MAX_RESAMPLED = 300; // beyond this, reshaped wires fade in instead

/** Name every state, group and wire, so two renders of a machine can be matched. */
export function keyGraph(svg: SVGSVGElement, machine: Pick<Machine, 'states' | 'modules'>) {
  const name = (id: string) => {
    const [, kind, index] = id.match(/^(state|module|group)_(\d+)$/) || [];
    if (kind === 'state') return `state:${machine.states[Number(index)]}`;
    return kind ? `${kind}:${machine.modules[Number(index)]?.name}` : id;
  };
  for (const node of svg.querySelectorAll<SVGGElement>('g.node, g.cluster'))
    node.dataset.key = name(node.id);
  for (const edge of svg.querySelectorAll<SVGGElement>('g.edge')) {
    const [tail, head] = (edge.querySelector(':scope > title')?.textContent || '').split('->');
    edge.dataset.key = `edge:${name(tail)}>${name(head || '')}`;
  }
}

function origin(svg: SVGSVGElement): Point {
  const matrix = svg.querySelector<SVGGElement>('g.graph')?.transform.baseVal.consolidate()?.matrix;
  return {x: matrix?.e || 0, y: matrix?.f || 0};
}
function centre(element: SVGGraphicsElement): Point {
  const box = element.getBBox();
  return {x: box.x + box.width / 2, y: box.y + box.height / 2};
}
function keyed(svg: SVGSVGElement) {
  return new Map([...svg.querySelectorAll<SVGGElement>('g[data-key]')].map(g => [g.dataset.key!, g]));
}
const median = (values: number[]) => values.sort((a, b) => a - b)[values.length >> 1] || 0;

export interface Edit {states: string[]; rules: [string, string][]}
/** The states and connections that differ between two versions of a machine. */
export function editedParts(before: MachineDefinition, after: MachineDefinition): Edit {
  const role = (d: MachineDefinition, state: string) => [d.start === state, d.accept.includes(state), d.reject.includes(state),
    Object.keys(d.groups).find(name => d.groups[name].includes(state))].join();
  const states = after.states.filter(state => !before.states.includes(state) || role(before, state) !== role(after, state));
  const text = (d: MachineDefinition) => new Set(d.transitions.map(rule => JSON.stringify([rule.from, rule.to, rule.tapes])));
  const old = text(before), next = text(after);
  const changed = [...old].filter(rule => !next.has(rule)).concat([...next].filter(rule => !old.has(rule)));
  const pairs = new Set(changed.map(rule => JSON.stringify((JSON.parse(rule) as string[]).slice(0, 2))));
  return {states, rules: [...pairs].map(pair => JSON.parse(pair) as [string, string])};
}

/** The middle of what was edited, in the diagram's coordinates; null when none of it is drawn. */
export function editedPoint(svg: SVGSVGElement, {states, rules}: Edit, groups: MachineDefinition['groups']): Point | null {
  const nodes = keyed(svg);
  const state = (name: string) => nodes.get(`state:${name}`)
    || nodes.get(`module:${Object.keys(groups).find(group => groups[group].includes(name))}`);
  let found = states.map(state);
  // A removed connection has no wire any more, so show the states it joined.
  if (!found.some(Boolean)) found = rules.flatMap(([from, to]) => {
    const wire = nodes.get(`edge:state:${from}>state:${to}`);
    return wire ? [wire] : [state(from), state(to)];
  });
  const boxes = found.flatMap(element => element ? [element.getBBox()] : []);
  return boxes.length ? middle(svg, boxes) : null;
}

function middle(svg: SVGSVGElement, boxes: {x: number; y: number; width: number; height: number}[]): Point {
  const shift = origin(svg);
  const left = Math.min(...boxes.map(b => b.x)), right = Math.max(...boxes.map(b => b.x + b.width));
  const top = Math.min(...boxes.map(b => b.y)), bottom = Math.max(...boxes.map(b => b.y + b.height));
  return {x: (left + right) / 2 + shift.x, y: (top + bottom) / 2 + shift.y};
}

/** The middle of the whole diagram, in its own coordinates. */
export function diagramCentre(svg: SVGSVGElement): Point {
  const {x, y, width, height} = svg.viewBox.baseVal;
  return {x: x + width / 2, y: y + height / 2};
}

/** How far the camera should move so that `anchor`, or a mostly unchanged diagram, stays still on screen. */
export function cameraShift(before: SVGSVGElement, after: SVGSVGElement, anchor?: string): Point {
  const old = keyed(before), from = origin(before), to = origin(after);
  const delta = (a: SVGGElement, b: SVGGElement) => {
    const first = centre(a), second = centre(b);
    return {x: second.x + to.x - first.x - from.x, y: second.y + to.y - first.y - from.y};
  };
  const next = keyed(after);
  if (anchor) {
    // A module is a node when collapsed and a box when expanded.
    const a = old.get(`module:${anchor}`) || old.get(`group:${anchor}`);
    const b = next.get(`module:${anchor}`) || next.get(`group:${anchor}`);
    if (a && b) return delta(a, b);
  }
  const moves = [...next].flatMap(([key, node]) => {
    const previous = key.startsWith('state:') || key.startsWith('module:') ? old.get(key) : undefined;
    return previous ? [delta(previous, node)] : [];
  });
  const shift = {x: median(moves.map(m => m.x)), y: median(moves.map(m => m.y))};
  // After a reshuffle there is no common movement to follow, and chasing one loses the graph.
  const together = moves.filter(m => Math.abs(m.x - shift.x) < 2 && Math.abs(m.y - shift.y) < 2).length;
  return together * 2 >= moves.length ? shift : {x: 0, y: 0};
}

const NUMBER = /-?\d*\.?\d+(?:e-?\d+)?/g;
/** Interpolate between two outlines; Graphviz paths are made of x,y pairs only. */
export function morph(from: string, to: string, shift: Point): ((t: number) => string) | null {
  const a = from.match(NUMBER)?.map(Number) || [], b = to.match(NUMBER)?.map(Number) || [];
  if (a.length !== b.length || from.replace(NUMBER, '') !== to.replace(NUMBER, '')) return null;
  const start = a.map((value, i) => value + (i % 2 ? shift.y : shift.x));
  if (start.every((value, i) => Math.abs(value - b[i]) < .5)) return () => to;
  const parts = to.split(NUMBER);
  return t => t === 1 ? to : parts.reduce((path, part, i) =>
    i ? path + (start[i - 1] + (b[i - 1] - start[i - 1]) * t).toFixed(2) + part : part, '');
}
function sample(path: SVGPathElement, shift: Point): Point[] {
  const length = path.getTotalLength();
  return Array.from({length: SAMPLES}, (_, i) => {
    const point = path.getPointAtLength(length * i / (SAMPLES - 1));
    return {x: point.x + shift.x, y: point.y + shift.y};
  });
}

/** Animate `after` from the picture in `before`. Both must be in the document: detached SVG has no geometry. */
export function animateGraph(before: SVGSVGElement, after: SVGSVGElement, shift: Point): Transition {
  const old = keyed(before), from = origin(before), to = origin(after);
  // Add to an old position to express it in the new diagram's coordinates.
  const offset = {x: from.x + shift.x - to.x, y: from.y + shift.y - to.y};
  const tweens: ((t: number) => void)[] = [];
  const ghosts: SVGElement[] = [];
  let resampled = 0;
  const fade = (element: SVGElement, start: number, end: number) =>
    tweens.push(t => {element.style.opacity = t === 1 && end ? '' : String(start + (end - start) * t);});
  for (const [key, group] of keyed(after)) {
    const previous = old.get(key);
    old.delete(key);
    if (!previous) {fade(group, 0, 1); continue;}
    const parts = [...previous.querySelectorAll<SVGGraphicsElement>(':scope > :not(title)')];
    for (const part of group.querySelectorAll<SVGGraphicsElement>(':scope > :not(title)')) {
      const index = parts.findIndex(other => other.tagName === part.tagName);
      if (index < 0) {fade(part, 0, 1); continue;}
      const match = parts.splice(index, 1)[0];
      if (part.tagName === 'path') {
        const target = part.getAttribute('d')!;
        const direct = morph(match.getAttribute('d')!, target, offset);
        if (direct) {
          if (direct(0) !== target) tweens.push(t => part.setAttribute('d', direct(t)));
        } else if (resampled++ < MAX_RESAMPLED) {
          const a = sample(match as SVGPathElement, offset), b = sample(part as SVGPathElement, {x: 0, y: 0});
          tweens.push(t => part.setAttribute('d', t === 1 ? target : 'M' + a.map((p, i) =>
            `${(p.x + (b[i].x - p.x) * t).toFixed(2)},${(p.y + (b[i].y - p.y) * t).toFixed(2)}`).join('L')));
        } else fade(part, 0, 1);
        continue;
      }
      const first = centre(match), second = centre(part);
      const dx = first.x + offset.x - second.x, dy = first.y + offset.y - second.y;
      if (Math.abs(dx) < .5 && Math.abs(dy) < .5) continue;
      tweens.push(t => {
        if (t === 1) part.removeAttribute('transform');
        else part.setAttribute('transform', `translate(${dx * (1 - t)} ${dy * (1 - t)})`);
      });
    }
  }
  // Whatever is left was removed: show it where it was while it fades away.
  const canvas = after.querySelector('g.graph');
  for (const group of old.values()) {
    const ghost = group.cloneNode(true) as SVGGElement;
    ghost.removeAttribute('id'); delete ghost.dataset.key;
    ghost.setAttribute('transform', `translate(${offset.x} ${offset.y})`);
    ghost.style.pointerEvents = 'none';
    // Removed boxes go underneath everything else, like the boxes that remain.
    if (ghost.classList.contains('cluster')) canvas?.insertBefore(ghost, canvas.querySelector('g'));
    else canvas?.append(ghost);
    ghosts.push(ghost);
    fade(ghost, 1, 0);
  }
  const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  let progress = 0, frame = 0, started: number | null = null;
  const apply = (t: number) => {for (const tween of tweens) tween(t);};
  const stop = () => {
    cancelAnimationFrame(frame);
    if (progress === 1) return;
    progress = 1; apply(1);
    ghosts.forEach(ghost => ghost.remove());
  };
  const step = (now: number) => {
    started ??= now;
    const linear = Math.min(1, (now - started) / DURATION);
    if (linear === 1) {stop(); return;}
    progress = linear < .5 ? 4 * linear ** 3 : 1 - (2 - 2 * linear) ** 3 / 2;
    apply(progress);
    frame = requestAnimationFrame(step);
  };
  if (reduced || !tweens.length) stop();
  else {apply(0); frame = requestAnimationFrame(step);}
  return {
    stop,
    atEnd(measure) {
      if (progress === 1) {measure(); return;}
      apply(1); measure(); apply(progress);
    },
  };
}
