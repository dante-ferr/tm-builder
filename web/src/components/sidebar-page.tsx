'use client';
import {createContext, useContext, useEffect, useRef, useState, type ReactNode} from 'react';
import {createPortal} from 'react-dom';
import {Icon} from './icon';

type Close = () => void;
interface Sidebar {host: HTMLElement | null; setHost: (host: HTMLElement | null) => void; claim: (close: {current: Close}) => () => void}
const SidebarContext = createContext<Sidebar | null>(null);

export function SidebarProvider({children}: {children: ReactNode}) {
  const [host, setHost] = useState<HTMLElement | null>(null);
  const current = useRef<{current: Close} | null>(null);
  const [claim] = useState(() => (close: {current: Close}) => {
    // One page at a time: opening a page closes the one before it.
    const previous = current.current;
    current.current = close;
    previous?.current();
    return () => {if (current.current === close) current.current = null;};
  });
  return <SidebarContext value={{host, setHost, claim}}>{children}</SidebarContext>;
}

/** Where pages appear. The sidebar's home page is hidden by CSS while this has content. */
export function SidebarPageHost() {
  return <div className="sidebar-page-host" ref={useContext(SidebarContext)!.setHost} />;
}

/** The sidebar's second page, used instead of overlays for editors, settings and notices. */
export function SidebarPage({title, onClose, children}: {title: string; onClose: Close; children: ReactNode}) {
  const {host, claim} = useContext(SidebarContext)!;
  const page = useRef<HTMLElement>(null);
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => claim(close), [claim]);
  useEffect(() => {
    // On narrow screens the sidebar sits above the graph, possibly out of view.
    page.current?.scrollIntoView({block: 'nearest'});
    const cancel = (event: KeyboardEvent) => {if (event.key === 'Escape') close.current();};
    window.addEventListener('keydown', cancel);
    return () => window.removeEventListener('keydown', cancel);
  }, [host]);
  return host && createPortal(<section className="sidebar-page" ref={page} aria-label={title}>
    <div className="sidebar-page-heading"><button type="button" className="icon-button" aria-label="Back to library" title="Back (Esc)" onClick={() => close.current()}><Icon name="left" size={15} /></button><h2>{title}</h2></div>
    {children}
  </section>, host);
}
