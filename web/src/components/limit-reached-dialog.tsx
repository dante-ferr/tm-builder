import {useEffect, useRef, useState} from 'react';
import type {Trace} from '../lib/types';
import {frameCount} from '../lib/timeline';
import {SidebarPage} from './sidebar-page';
import styles from './limit-reached-dialog.module.css';

const PREFERENCE = 'tm-builder-hide-limit-notification';

export function LimitReachedDialog({trace}: {trace: Trace | null}) {
  const suppressed = useRef(false);
  const [doNotShowAgain, setDoNotShowAgain] = useState(false);
  const [shown, setShown] = useState<Trace | null>(null);

  useEffect(() => {
    let hide = suppressed.current;
    try {hide = window.localStorage.getItem(PREFERENCE) === 'true' || hide;} catch { /* Keep the session preference when storage is unavailable. */ }
    setShown(trace?.status === 'RUNNING' && !hide ? trace : null);
  }, [trace]);

  function changePreference(checked: boolean) {
    suppressed.current = checked;
    setDoNotShowAgain(checked);
    try {
      if (checked) window.localStorage.setItem(PREFERENCE, 'true');
      else window.localStorage.removeItem(PREFERENCE);
    } catch { /* The preference still applies for this session. */ }
  }

  if (!trace || shown !== trace) return null;
  return <SidebarPage title="Execution limit reached" onClose={() => setShown(null)}><div className={styles.notice} role="alert">
    <p>{trace.model === 'nondeterministic'
      ? 'The search reached its step or configuration limit before it could finish.'
      : `The machine had not halted after ${(frameCount(trace) - 1).toLocaleString()} steps. Execution was stopped at your step limit.`}</p>
    <p>This does not prove the machine will run forever. Inspect the recorded timeline, or raise the step limit and run again.</p>
    <label className={styles.preference}><input type="checkbox" checked={doNotShowAgain} onChange={event => changePreference(event.target.checked)} />Do not show again</label>
    <div className={styles.actions}><button type="button" className="primary" onClick={() => setShown(null)}>Inspect timeline</button></div>
  </div></SidebarPage>;
}
