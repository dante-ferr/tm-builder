'use client';
import {useEffect, useMemo, useRef, useState} from 'react';
import {advanceBy, initialPlayback} from '../lib/playback';
import type {Trace} from '../lib/types';
import {frameAt, frameCount} from '../lib/timeline';

// Wider than any screen; the tape rows show only the cells that fit.
const TAPE_RADIUS = 60;

export function usePlayback(trace: Trace | null) {
  const [cursor, setCursor] = useState(initialPlayback);
  const [speed, setSpeed] = useState(2);
  const [stateBreak, setStateBreak] = useState('');
  const [ruleBreak, setRuleBreak] = useState('');
  const [follow, setFollow] = useState(true);
  const [pauseAtCheckpoints, setPauseAtCheckpoints] = useState(false);
  const stops = useMemo(() => new Set(pauseAtCheckpoints ? trace?.checkpoints?.flatMap(item => item.step ?? []) : []), [trace, pauseAtCheckpoints]);
  useEffect(() => { setCursor(initialPlayback); }, [trace]);
  // When the last tick was due, so that time spent rendering still counts.
  const clock = useRef<number | null>(null);
  useEffect(() => {
    if (!cursor.playing || !trace) {clock.current = null; return;}
    // Browsers cannot tick every fraction of a millisecond, so fast playback runs
    // one tick per frame and advances all the phases that came due.
    const phase = 1000 / speed / 4;
    clock.current ??= performance.now();
    const timer = setTimeout(() => {
      const now = performance.now();
      const since = Math.max(clock.current ?? now, now - 250);
      const due = Math.max(1, Math.floor((now - since) / phase));
      clock.current = Math.min(now, since + due * phase);
      setCursor(current => advanceBy(current, trace, due, stateBreak, ruleBreak, stops));
    }, Math.max(16, phase));
    return () => clearTimeout(timer);
  }, [cursor, trace, speed, stateBreak, ruleBreak, stops]);
  const frame = trace ? frameAt(trace, cursor.position, TAPE_RADIUS) : undefined;
  const pending = cursor.phase && trace ? frameAt(trace, cursor.position + 1, TAPE_RADIUS) : undefined;
  const count = trace ? frameCount(trace) : 0;
  const rule = pending?.transition || frame?.transition;
  // `sought` marks a moment the user picked, so the graph follows it while paused.
  const seek = (position: number) => setCursor({position, phase: 0, playing: false, breakpoint: false, sought: true});
  return {
    ...cursor, frame, rule, count, tapes: (cursor.phase === 3 ? pending : frame)?.tapes,
    atEnd: Boolean(trace && cursor.position === count - 1 && !cursor.phase),
    speed, setSpeed, stateBreak, setStateBreak, ruleBreak, setRuleBreak, follow, setFollow, seek,
    pauseAtCheckpoints, setPauseAtCheckpoints,
    pause: () => setCursor(current => ({...current, playing: false})),
    toggle: () => setCursor(current => ({...current, playing: !current.playing, breakpoint: false})),
  };
}
export type PlaybackController = ReturnType<typeof usePlayback>;
