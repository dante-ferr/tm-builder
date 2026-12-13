import assert from 'node:assert/strict';
import test from 'node:test';
import {morph} from '../src/lib/graph-transition';

test('wires with the same shape slide into their new place', () => {
  const frame = morph('M0,0C10,0 20,0 30,0', 'M0,-10C10,-10 20,-10 30,-10', {x: 0, y: 0})!;
  assert.equal(frame(.5), 'M0.00,-5.00C10.00,-5.00 20.00,-5.00 30.00,-5.00');
  assert.equal(frame(1), 'M0,-10C10,-10 20,-10 30,-10');
});

test('a camera shift alone leaves wires still', () => {
  const to = 'M5,7C5,8 5,9 5,10';
  assert.equal(morph('M0,0C0,1 0,2 0,3', to, {x: 5, y: 7})!(0), to);
});

test('wires with a different number of bends need resampling', () => {
  assert.equal(morph('M0,0C1,1 2,2 3,3', 'M0,0C1,1 2,2 3,3C4,4 5,5 6,6', {x: 0, y: 0}), null);
});
