import type {Checkpoint} from './types';

export type ReachedCheckpoint = Checkpoint & {step: number};

/** Checkpoints in execution order. The ones the run never reaches go last. */
export function orderCheckpoints(checkpoints: Checkpoint[] = []): Checkpoint[] {
  return [...checkpoints].sort((a, b) => (a.step ?? Infinity) - (b.step ?? Infinity));
}

const reached = (item: Checkpoint): item is ReachedCheckpoint => item.step !== null;

/** The phase that contains a position: the last checkpoint at or before it. */
export function currentCheckpoint(checkpoints: Checkpoint[], position: number) {
  return orderCheckpoints(checkpoints).filter(reached).filter(item => item.step <= position).at(-1);
}

/** Going back first returns to the start of the current phase, like a media player. */
export function adjacentStep(checkpoints: Checkpoint[], position: number, direction: -1 | 1) {
  const steps = orderCheckpoints(checkpoints).filter(reached).map(item => item.step);
  return direction < 0 ? steps.filter(step => step < position).at(-1) : steps.find(step => step > position);
}

/** The top-level `checkpoints` block of a setup file, so editing tapes does not drop it. */
export function checkpointsBlock(setup: string): string {
  const lines = setup.split('\n');
  const start = lines.findIndex(line => /^checkpoints\s*:/.test(line));
  if (start < 0) return '';
  let end = start + 1;
  // Indented lines, column-zero list items, closing brackets and comments belong to the block.
  while (end < lines.length && /^(\s|-(?!--)|[\]}#]|$)/.test(lines[end])) end++;
  return lines.slice(start, end).join('\n').trimEnd();
}
