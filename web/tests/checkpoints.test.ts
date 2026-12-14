import assert from 'node:assert/strict';
import test from 'node:test';
import {adjacentStep, checkpointsBlock, currentCheckpoint, orderCheckpoints} from '../src/lib/checkpoints';
import {advancePlayback, initialPlayback} from '../src/lib/playback';
import type {Trace} from '../src/lib/types';

const list = [{name: 'End', step: 9}, {name: 'Never', step: null}, {name: 'Start', step: 0}, {name: 'Middle', step: 4}];

test('checkpoints are shown in execution order with unreached ones last', () => {
  assert.deepEqual(orderCheckpoints(list).map(item => item.name), ['Start', 'Middle', 'End', 'Never']);
  assert.equal(currentCheckpoint(list, 5)?.name, 'Middle');
  assert.equal(currentCheckpoint(list, 9)?.name, 'End');
  assert.equal(currentCheckpoint([], 3), undefined);
});

test('previous and next jump between phase starts', () => {
  assert.equal(adjacentStep(list, 6, -1), 4);
  assert.equal(adjacentStep(list, 4, -1), 0);
  assert.equal(adjacentStep(list, 0, -1), undefined);
  assert.equal(adjacentStep(list, 4, 1), 9);
  assert.equal(adjacentStep(list, 9, 1), undefined);
});

test('playback can stop on arrival at a checkpoint', () => {
  const frame = (step: number) => ({state: 'q', step, tapes: []});
  const trace = {frames: [frame(0), frame(1), frame(2)]} as unknown as Trace;
  let cursor = {...initialPlayback, playing: true};
  for (let phase = 0; phase < 4; phase++) cursor = advancePlayback(cursor, trace, '', '', new Set([1]));
  assert.deepEqual(cursor, {position: 1, phase: 0, playing: false, breakpoint: true});
});

test('the checkpoints block survives rewriting the tapes of a setup', () => {
  const block = 'checkpoints:\n  - {name: A, step: 1}\n# note\n- {name: B, state: q}';
  assert.equal(checkpointsBlock(`tapes: []\n${block}\n`), block);
  assert.equal(checkpointsBlock(`${block}\ntapes: []`), block);
  assert.equal(checkpointsBlock('checkpoints: [{name: A, step: 1}]\ntapes: []'), 'checkpoints: [{name: A, step: 1}]');
  assert.equal(checkpointsBlock('tapes: []'), '');
});
