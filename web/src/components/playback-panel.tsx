import {useEffect, useLayoutEffect, useRef, useState} from 'react';
import type {PlaybackController} from '../hooks/use-playback';
import {adjacentStep, currentCheckpoint, orderCheckpoints} from '../lib/checkpoints';
import type {Machine, Tape, Trace, Transition} from '../lib/types';
import {MAX_SPEED} from '../lib/playback';
import {Icon} from './icon';

function TapeRow({tape, index, phase, rule}: {tape: Tape; index: number; phase: number; rule?: Transition}) {
  const viewport = useRef<HTMLDivElement>(null);
  const [fit, setFit] = useState(17);
  useLayoutEffect(() => {
    // As many cells as fit at the minimum cell width; CSS stretches them over the rest.
    const target = viewport.current;
    if (!target) return;
    const measure = () => {
      const width = target.clientWidth, cell = parseFloat(getComputedStyle(target).getPropertyValue('--cell-width'));
      if (width && cell) setFit(Math.max(1, Math.floor(width / cell)));
    };
    measure();
    const observer = new ResizeObserver(measure); observer.observe(target);
    return () => observer.disconnect();
  }, []);
  // An odd window keeps the head in the middle.
  const middle = tape.head - tape.left;
  const reach = Math.max(0, Math.min(Math.floor((fit - 1) / 2), middle, tape.cells.length - 1 - middle));
  const action = rule?.tapes[index];
  return <div className="tape"><div className="tape-label" title={`Tape ${index + 1}`}><span>T{index + 1}</span><small>head <b>{tape.head}</b></small></div><div className="tape-window" ref={viewport}><div className="cells">{tape.cells.slice(middle - reach, middle + reach + 1).map((symbol, offset) => {
    const address = tape.head - reach + offset, head = address === tape.head, written = phase === 2 && head;
    return <div key={offset} className={`cell ${head ? 'head' : ''} ${written ? 'written' : ''}`}><span>{written ? action?.[1] ?? symbol : symbol}</span><small>{address}</small></div>;
  })}</div></div><div className="tape-action" title={action ? `Read ${action[0]}, write ${action[1]}, move ${action[2]}` : undefined}>{action && <>{action[0]}<i>→</i>{action[1]}<i>,</i><b>{action[2]}</b></>}</div></div>;
}
export function PlaybackPanel({trace, machine, message, playback: p, expanded, onExpandedChange}: {trace: Trace | null; machine: Machine | null; message: string; playback: PlaybackController; expanded: boolean; onExpandedChange: (value: boolean) => void}) {
  useEffect(() => {if (trace) onExpandedChange(true);}, [trace, onExpandedChange]);
  const [speedText, setSpeedText] = useState(String(p.speed));
  const lastSpeed = useRef(p.speed);
  useEffect(() => {
    if (lastSpeed.current !== p.speed) {
      lastSpeed.current = p.speed;
      setSpeedText(String(p.speed));
    }
  }, [p.speed]);
  function changeSpeedText(value: string) {
    setSpeedText(value);
    if (/^\d+$/.test(value)) {
      const numeric = Number(value);
      if (numeric >= 1 && numeric <= MAX_SPEED) p.setSpeed(numeric);
    }
  }
  function normalizeSpeedText() {
    if (!/^\d+$/.test(speedText) || Number(speedText) < 1 || Number(speedText) > MAX_SPEED)
      setSpeedText(String(p.speed));
  }
  const checkpoints = orderCheckpoints(trace?.checkpoints);
  const phaseName = currentCheckpoint(checkpoints, p.position);
  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if ((event.key !== '[' && event.key !== ']') || event.metaKey || (event.ctrlKey && !event.altKey)) return;
      if ((event.target as Element)?.closest?.('input:not([type="range"]):not([type="checkbox"]), textarea, select, [contenteditable="true"]')) return;
      const step = adjacentStep(trace?.checkpoints || [], p.position, event.key === '[' ? -1 : 1);
      if (step === undefined) return;
      event.preventDefault(); p.seek(step);
    };
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  });
  return <section className={`playback-panel playback-dock ${expanded ? 'is-expanded' : ''}`} aria-labelledby="playback-title">
    <button className="playback-dock-toggle" type="button" aria-label="Playback & debugger" aria-expanded={expanded} aria-controls="playback-body" onClick={() => onExpandedChange(!expanded)} title={expanded ? 'Collapse playback and debugger' : 'Expand playback and debugger'}>
      <span className="panel-title"><Icon name="tape" size={17} /><h2 id="playback-title">Playback &amp; debugger</h2></span>
      <span className="dock-summary">{p.frame && <span>{p.frame.state} · Step {p.frame.step.toLocaleString()}</span>}<span className={`trace-badge ${trace && p.atEnd ? trace.status.toLowerCase() : ''}`}>{trace ? p.atEnd ? trace.status === 'RUNNING' ? 'Limit reached' : trace.status : p.playing ? 'Playing' : 'Paused' : 'No trace loaded'}</span><Icon name="chevron" size={16} style={{transform: expanded ? 'rotate(0deg)' : 'rotate(180deg)'}} /></span>
    </button>
    <div id="playback-body" className="playback-dock-body" hidden={!expanded}>
    <div className="playback-controls"><div className="transport"><button className="icon-button" onClick={() => p.seek(0)} disabled={!trace} title="Reset" aria-label="Reset"><Icon name="reset" size={16} /></button><button className="icon-button" onClick={() => p.seek(p.phase ? p.position : Math.max(0, p.position - 1))} disabled={!trace || (!p.position && !p.phase)} aria-label="Back one step"><Icon name="back" size={16} /></button><button className="play-button" onClick={p.toggle} disabled={!trace || p.atEnd}><Icon name={p.playing ? 'pause' : 'play'} size={15} />{p.playing ? 'Pause' : 'Play'}</button><button className="icon-button" onClick={() => p.seek(Math.min((p.count || 1) - 1, p.position + 1))} disabled={!trace || p.atEnd} aria-label="Next step"><Icon name="next" size={16} /></button></div>
      <div className="speed-control"><label htmlFor="playback-speed"><span>Speed</span><input id="playback-speed" aria-label="Playback speed" type="range" min={0} max={Math.log10(MAX_SPEED) * 100} step={1} value={Math.round(Math.log10(p.speed) * 100)} aria-valuetext={`${p.speed} steps per second`} onChange={event => p.setSpeed(Math.round(10 ** (Number(event.target.value) / 100)))} /></label><label htmlFor="playback-speed-text"><span className="sr-only">Speed in steps per second</span><input id="playback-speed-text" aria-label="Speed in steps per second" type="text" inputMode="numeric" value={speedText} onChange={event => changeSpeedText(event.target.value)} onBlur={normalizeSpeedText} /></label></div>
      <label className="inline-check follow-check"><input type="checkbox" checked={p.follow} onChange={event => p.setFollow(event.target.checked)} />Follow active state</label>
      {checkpoints.length > 0 && <label className="inline-check" title="Stop playing on arrival at each checkpoint. Keys [ and ] jump between them."><input type="checkbox" checked={p.pauseAtCheckpoints} onChange={event => p.setPauseAtCheckpoints(event.target.checked)} />Pause at checkpoints</label>}
      <label className="timeline"><span className="sr-only">Timeline</span><input id="timeline" type="range" min={0} max={(p.count || 1) - 1} value={p.position} disabled={!trace} onInput={event => p.seek(Number(event.currentTarget.value))} /></label>
      <span className="step-counter">{String(p.frame?.step || 0).padStart(3, '0')} <span>/ {String((p.count || 1) - 1).padStart(3, '0')}</span></span>
    </div>
    {checkpoints.length > 0 && <nav className="checkpoints" aria-label="Checkpoints">
      <ol>{checkpoints.map((item, index) => <li key={index}><button type="button" disabled={item.step === null} aria-current={item === phaseName ? 'step' : undefined} title={item.step === null ? 'This run does not reach it' : `Go to step ${item.step.toLocaleString()}`} onClick={() => p.seek(item.step!)}><span>{index + 1}</span>{item.name}</button></li>)}</ol>
    </nav>}
    <div className="debugger-output"><div id="execution" role="status">{p.frame ? <><span className="state-label">STATE</span> <strong>{p.frame.state}</strong><span className="rule-summary">{p.rule ? `Rule ${p.rule.index + 1}: ${p.rule.source} → ${p.rule.to}` : 'Initial configuration'}</span><span className="phase-label">{['', 'Read', 'Write', 'Move'][p.phase]}{p.breakpoint ? p.pauseAtCheckpoints && phaseName?.step === p.position ? ' · Checkpoint' : ' · Breakpoint' : ''}</span>{p.atEnd && <span className="stop-reason">{trace?.reason}</span>}</> : <span className="muted">{message}</span>}</div>
      {trace?.model === 'nondeterministic' && <p className="trace-note">One accepting path, or the last explored path. Final status describes the whole bounded search.</p>}
      {p.tapes && <div className={`tapes ${p.tapes.length > 3 ? 'is-dense' : ''}`}>{p.tapes.map((tape, index) => <TapeRow key={index} tape={tape} index={index} phase={p.phase} rule={p.rule} />)}</div>}
    </div>
    <details className="breakpoints"><summary>Breakpoints<span className="subtle">Pause where it matters</span></summary><div><label>Break on state<input value={p.stateBreak} onChange={event => p.setStateBreak(event.target.value)} placeholder="State name" list="states" /></label><datalist id="states">{machine?.states.map(state => <option key={state} value={state} />)}</datalist><label>Break before rule<input type="number" min={1} value={p.ruleBreak} onChange={event => p.setRuleBreak(event.target.value)} placeholder="Rule number" /></label></div></details>
    </div>
  </section>;
}
