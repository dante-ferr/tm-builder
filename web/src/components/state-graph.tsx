'use client';
import {useEffect, useLayoutEffect, useRef, useState, type ReactNode} from 'react';
import {mountGraphNavigation} from '../graph-navigation';
import {api, errorMessage} from '../lib/api';
import {boundsInSvg, centerInSvg} from '../lib/graph-geometry';
import {animateGraph, cameraShift, diagramCentre, editedParts, editedPoint, keyGraph, type Transition} from '../lib/graph-transition';
import type {Machine} from '../lib/types';
import type {PlaybackController} from '../hooks/use-playback';
import {Icon} from './icon';
import {ExportDialog} from './export-dialog';

type Navigation = ReturnType<typeof mountGraphNavigation>;
// Starting Graphviz takes a while, so every render shares one instance.
let graphviz: Promise<import('@viz-js/viz').Viz> | null = null;
function loadGraphviz() {
  return graphviz ||= import('@viz-js/viz').then(module => module.instance())
    .catch(error => {graphviz = null; throw error;});
}

export interface GraphAnchor {state?: string; from?: string; to?: string; group?: string; point?: {x: number; y: number}}
export interface GraphEditor {key: string; anchor: GraphAnchor; content: ReactNode; height: number}
export function StateGraph({machine, playback: p, onState, onEdge, onGroup, selectedState, selectedGroup, tools, actions, help, machineIssue, inlineEditor, settings, addingState, onCanvas}: {
  machine: Machine | null; playback: PlaybackController;
  onState?: (state: string) => void; onEdge?: (from: string, to: string) => void; onGroup?: (group: string) => void;
  selectedState?: string | null; selectedGroup?: string | null;
  tools?: ReactNode; actions?: ReactNode; help?: ReactNode; inlineEditor?: GraphEditor | null; settings?: ReactNode;
  machineIssue?: string;
  addingState?: boolean; onCanvas?: (point: {x: number; y: number}) => void;
}) {
  const graph = useRef<HTMLDivElement>(null);
  const navigation = useRef<Navigation | null>(null);
  const activeEditor = useRef<{key: string; x: number; y: number; height: number; halfHeight: number} | null>(null);
  const editorOffsets = useRef(new Map<string, {x: number; y: number}>());
  const editorHandle = useRef<HTMLButtonElement>(null);
  const editorLayer = useRef<HTMLDivElement>(null);
  const editorDrag = useRef<{pointerId: number; x: number; y: number; offset: {x: number; y: number}} | null>(null);
  const [draggingEditor, setDraggingEditor] = useState(false);
  // What is on screen. It stays until the next diagram is ready, so it can move into place.
  const [drawn, setDrawn] = useState<{svg: SVGSVGElement; machine: Machine; dot: string; collapsed: string[]; legend: Machine['legend']} | null>(null);
  const drawnRef = useRef(drawn);
  const svg = drawn?.svg || null;
  const graphMachine = drawn?.machine || null;
  const transition = useRef<Transition | null>(null);
  const revealedEditor = useRef<string | null>(null);
  const [editorPosition, setEditorPosition] = useState<{x: number; y: number} | null>(null);
  const [renderError, setRenderError] = useState('');
  const [rendering, setRendering] = useState(false);
  const [legendOpen, setLegendOpen] = useState(false);
  const [collapsed, setCollapsed] = useState<string[]>([]);
  const [view, setView] = useState<{key: string; dot: string; legend: Machine['legend']} | null>(null);
  const viewKey = machine ? `${machine.revision}|${collapsed.join('\0')}` : '';
  const shown = !machine ? null : !collapsed.length ? {dot: machine.dot, legend: machine.legend} : view?.key === viewKey ? view : null;
  useEffect(() => {setCollapsed([]);}, [machine?.path]);
  useEffect(() => {
    if (!machine || !collapsed.length) return;
    const controller = new AbortController();
    api.view(machine.revision, collapsed, controller.signal)
      .then(result => setView({key: viewKey, ...result}))
      .catch(error => {if (!controller.signal.aborted) setRenderError(errorMessage(error));});
    return () => controller.abort();
  }, [machine, collapsed, viewKey]);
  const stopFollow = useRef(() => p.setFollow(false));
  stopFollow.current = () => p.setFollow(false);
  function positionEditor() {
    const anchor = activeEditor.current, nav = navigation.current;
    if (!anchor || !nav) return;
    const position = nav.project(anchor.x, anchor.y);
    const offset = editorOffsets.current.get(anchor.key) || {x: 0, y: 0};
    const halfHeight = Math.abs(nav.project(anchor.x, anchor.y + anchor.halfHeight).y - position.y);
    const next = {x: position.x + offset.x, y: position.y - anchor.height / 2 - halfHeight - 12 + offset.y};
    setEditorPosition(current => current?.x === next.x && current?.y === next.y ? current : next);
  }
  function moveEditor(x: number, y: number) {
    const anchor = activeEditor.current;
    if (!anchor) return;
    const offset = editorOffsets.current.get(anchor.key) || {x: 0, y: 0};
    editorOffsets.current.set(anchor.key, {x: offset.x + x, y: offset.y + y});
    positionEditor();
  }
  function stopEditorDrag(target: HTMLButtonElement | null = editorHandle.current) {
    const pointerId = editorDrag.current?.pointerId;
    editorDrag.current = null; setDraggingEditor(false);
    if (pointerId !== undefined && target?.hasPointerCapture(pointerId)) target.releasePointerCapture(pointerId);
  }
  useEffect(() => {
    const target = graph.current!;
    const lifetime = new AbortController();
    const nav = mountGraphNavigation(target, lifetime.signal, () => stopFollow.current(), positionEditor);
    navigation.current = nav;
    const observer = new ResizeObserver(() => nav.resize()); observer.observe(target);
    const finishDrag = () => stopEditorDrag();
    window.addEventListener('pointermove', event => {
      const drag = editorDrag.current, anchor = activeEditor.current;
      if (!drag || !anchor || drag.pointerId !== event.pointerId) return;
      editorOffsets.current.set(anchor.key, {x: drag.offset.x + event.clientX - drag.x, y: drag.offset.y + event.clientY - drag.y});
      positionEditor();
    }, {signal: lifetime.signal});
    for (const event of ['pointerup', 'pointercancel', 'mouseup', 'blur'])
      window.addEventListener(event, finishDrag, {signal: lifetime.signal});
    return () => {observer.disconnect(); nav.stopPan(); nav.stopFollowing(); lifetime.abort(); navigation.current = null;};
  }, []);
  useEffect(() => {
    let disposed = false;
    const show = (next: typeof drawn) => {drawnRef.current = next; setDrawn(next);};
    const clear = () => {transition.current?.stop(); transition.current = null; graph.current?.replaceChildren(); show(null);};
    setRenderError('');
    if (!machine) {clear(); setRendering(false); return;}
    if (!shown) return; // a collapsed view is on its way
    const previous = drawnRef.current?.machine.path === machine.path ? drawnRef.current : null;
    const next = {machine, dot: shown.dot, collapsed, legend: shown.legend};
    if (previous?.dot === shown.dot) {show({...next, svg: previous.svg}); return;}
    setRendering(true);
    loadGraphviz().then(viz => {
      if (disposed) return;
      const diagram = viz.renderSVGElement(shown.dot);
      diagram.setAttribute('role', 'group'); diagram.setAttribute('aria-label', 'Machine state graph');
      keyGraph(diagram, machine);
      transition.current?.stop(); transition.current = null;
      // The old diagram stays beside the new one until both have been measured.
      graph.current?.append(diagram);
      let shift = {x: 0, y: 0};
      const camera = navigation.current;
      if (previous && camera) {
        const toggled = [...collapsed, ...previous.collapsed].filter(name => collapsed.includes(name) !== previous.collapsed.includes(name));
        // Look at what was edited; hold a collapsed or expanded module where it was.
        const target = toggled.length > 1 ? diagramCentre(diagram) : toggled.length ? null
          : editedPoint(diagram, editedParts(previous.machine.definition, machine.definition), machine.definition.groups);
        const centre = camera.centre();
        shift = target ? {x: target.x - centre.x, y: target.y - centre.y} : cameraShift(previous.svg, diagram, toggled[0]);
      }
      camera?.setDiagram(diagram, {fit: !previous, shift});
      if (previous) transition.current = animateGraph(previous.svg, diagram, shift);
      for (const child of [...graph.current?.children || []]) if (child !== diagram) child.remove();
      show({...next, svg: diagram});
    }).catch(error => {if (!disposed) {clear(); setRenderError(errorMessage(error));}})
      .finally(() => {if (!disposed) setRendering(false);});
    return () => {disposed = true;};
  }, [machine, shown?.dot]);
  useEffect(() => {
    if (!svg || !graphMachine) return;
    svg.querySelectorAll('.active-state, .active-rule').forEach(node => node.classList.remove('active-state', 'active-rule'));
    const node = p.frame ? svg.querySelector<SVGGraphicsElement>(`#state_${graphMachine.states.indexOf(p.frame.state)}`) : null;
    node?.classList.add('active-state');
    if (p.rule) svg.querySelector(`#edge_${graphMachine.states.indexOf(p.rule.source)}_${graphMachine.states.indexOf(p.rule.to)}`)?.classList.add('active-rule');
    const follow = () => navigation.current?.follow(node);
    if (transition.current) transition.current.atEnd(follow); else follow();
  }, [svg, graphMachine, p.frame, p.rule]);
  useEffect(() => {
    if (p.playing && p.follow) navigation.current?.startFollowing(svg?.querySelector<SVGGraphicsElement>('.active-state') || null);
    else navigation.current?.stopFollowing();
  }, [p.playing, p.follow, svg]);
  useEffect(() => {
    if (!svg || !graphMachine) return;
    const controller = new AbortController();
    const groupNames = Object.keys(graphMachine.definition.groups);
    for (const node of svg.querySelectorAll<SVGGElement>('.node, .edge, .cluster')) {
      const state = node.id.match(/^state_(\d+)$/);
      const edge = node.id.match(/^edge_(\d+)_(\d+)$/);
      const cluster = node.id.match(/^group_(\d+)$/);
      const groupName = cluster ? groupNames[Number(cluster[1])] : undefined;
      const activate = state && onState ? () => onState(graphMachine.states[Number(state[1])])
        : edge && onEdge ? () => onEdge(graphMachine.states[Number(edge[1])], graphMachine.states[Number(edge[2])])
        : groupName && onGroup ? () => onGroup(groupName) : null;
      node.classList.toggle('edit-selected', Boolean(
        (state && graphMachine.states[Number(state[1])] === selectedState) || (groupName && groupName === selectedGroup)));
      if (!activate) continue;
      node.setAttribute('tabindex', '0'); node.setAttribute('role', 'button');
      node.setAttribute('aria-label', state ? `State ${graphMachine.states[Number(state[1])]}` : groupName ? `Group ${groupName}` : `Transitions ${graphMachine.states[Number(edge![1])]} to ${graphMachine.states[Number(edge![2])]}`);
      node.classList.add('editable');
      node.addEventListener('click', event => {event.stopPropagation(); activate();}, {signal: controller.signal});
      node.addEventListener('keydown', event => {
        if (event.key === 'Enter' || event.key === ' ') {event.preventDefault(); event.stopPropagation(); activate();}
      }, {signal: controller.signal});
    }
    return () => {
      controller.abort();
      svg.querySelectorAll('.editable').forEach(node => {node.classList.remove('editable'); node.removeAttribute('tabindex'); node.removeAttribute('role'); node.removeAttribute('aria-label');});
    };
  }, [svg, graphMachine, onState, onEdge, onGroup, selectedState, selectedGroup]);
  useEffect(() => {
    if (!svg || !graphMachine) return;
    const controller = new AbortController();
    for (const node of svg.querySelectorAll<SVGGElement>('.node, .cluster')) {
      const module = node.id.match(/^module_(\d+)$/), group = node.id.match(/^group_(\d+)$/);
      const target = graphMachine.modules[Number((module || group)?.[1])];
      if (!target) continue;
      node.classList.add('collapsible');
      const title = module ? `Double-click to expand ${target.name}` : `Double-click to collapse ${target.name}`;
      node.querySelector('title')?.remove();
      const label = document.createElementNS('http://www.w3.org/2000/svg', 'title'); label.textContent = title; node.prepend(label);
      node.addEventListener('dblclick', event => {
        event.stopPropagation();
        setCollapsed(current => module ? current.filter(name => name !== target.name) : [...new Set([...current, target.name])]);
      }, {signal: controller.signal});
    }
    return () => controller.abort();
  }, [svg, graphMachine]);
  useEffect(() => {
    setEditorPosition(null);
    if (!inlineEditor) revealedEditor.current = null;
    if (!svg || !graphMachine || !inlineEditor) return;
    const {anchor, height} = inlineEditor;
    const state = anchor.state ? svg.querySelector<SVGGraphicsElement>(`#state_${graphMachine.states.indexOf(anchor.state)}`) : null;
    const edge = anchor.from ? svg.querySelector<SVGGraphicsElement>(`#edge_${graphMachine.states.indexOf(anchor.from)}_${graphMachine.states.indexOf(anchor.to!)}`) : null;
    const groupIndex = anchor.group ? Object.keys(graphMachine.definition.groups).indexOf(anchor.group) : -1;
    const cluster = groupIndex >= 0 ? svg.querySelector<SVGGraphicsElement>(`#group_${groupIndex}`) : null;
    const clusterLabel = cluster?.querySelector<SVGGraphicsElement>(':scope > text') || null;
    const target = state || edge || cluster;
    const place = () => {
      let point = anchor.point;
      if (target) {
        const text = edge?.querySelector<SVGGraphicsElement>('text') || clusterLabel;
        point = centerInSvg(svg, text || target);
      } else if (anchor.from && anchor.to) {
        const a = svg.querySelector<SVGGraphicsElement>(`#state_${graphMachine.states.indexOf(anchor.from)}`);
        const b = svg.querySelector<SVGGraphicsElement>(`#state_${graphMachine.states.indexOf(anchor.to)}`);
        if (a && b) {const first = centerInSvg(svg, a), second = centerInSvg(svg, b); point = {x: (first.x + second.x) / 2, y: (first.y + second.y) / 2};}
      }
      point ||= {x: svg.viewBox.baseVal.width / 2, y: svg.viewBox.baseVal.height / 2};
      // Keep the item visible below its editor; camera movement never changes zoom.
      const item = state || edge?.querySelector<SVGGraphicsElement>('text') || clusterLabel;
      const halfHeight = item ? boundsInSvg(svg, item).height / 2 : 0;
      target?.classList.add(state ? 'editing-node' : edge ? 'editing-edge' : 'editing-cluster');
      activeEditor.current = {...point, height, halfHeight, key: inlineEditor.key};
      // Redrawing the machine moves the camera only if the editor's item left the view.
      const seen = navigation.current?.project(point.x, point.y), canvas = graph.current!;
      const inView = seen && seen.x > 0 && seen.y > 0 && seen.x < canvas.clientWidth && seen.y < canvas.clientHeight;
      if (revealedEditor.current === inlineEditor.key && inView) positionEditor();
      else navigation.current?.reveal(point.x, point.y, {offsetY: -height / 2 - 6});
      revealedEditor.current = inlineEditor.key;
    };
    if (transition.current) transition.current.atEnd(place); else place();
    return () => {activeEditor.current = null; editorDrag.current = null; setDraggingEditor(false); target?.classList.remove('editing-node', 'editing-edge', 'editing-cluster');};
  }, [svg, graphMachine, inlineEditor?.key]);
  useLayoutEffect(() => {
    const layer = editorLayer.current, anchor = activeEditor.current;
    if (!layer || !anchor) return;
    const height = layer.offsetHeight;
    if (!height || Math.abs(anchor.height - height) < 1) return;
    anchor.height = height;
    positionEditor();
  }, [editorPosition, inlineEditor?.key, inlineEditor?.height]);
  return <section className="graph-panel panel" id="graph-panel" aria-label="State graph">
    <div className="panel-heading"><div className="panel-title"><Icon name="graph" size={17} /><h2>State graph</h2><span className="subtle">{machine ? `${machine.states.length} states${Object.keys(machine.definition.groups).length ? ` · ${Object.keys(machine.definition.groups).length} ${Object.keys(machine.definition.groups).length === 1 ? 'group' : 'groups'}` : ''} · ${machine.tapes} ${machine.tapes === 1 ? 'tape' : 'tapes'}` : 'Visualization'}</span></div><div className="graph-actions">{tools}<div className="graph-view-tools" role="toolbar" aria-label="Graph view tools"><button className="icon-button" onClick={() => navigation.current?.zoom(.8)} disabled={!svg} aria-label="Zoom out" title="Zoom out"><Icon name="minus" size={16} /></button><button className="icon-button" onClick={() => navigation.current?.zoom(1.25)} disabled={!svg} aria-label="Zoom in" title="Zoom in"><Icon name="plus" size={16} /></button><button className="icon-button" onClick={() => navigation.current?.fit()} disabled={!svg} aria-label="Fit view" title="Fit view"><Icon name="fit" size={16} /></button></div>{machine && machine.modules.length > 1 && <><button type="button" className="text-button" aria-pressed={collapsed.length === machine.modules.length} title="Show every module as one node" onClick={() => setCollapsed(machine.modules.map(m => m.name))}>Overview</button><button type="button" className="text-button" aria-pressed={!collapsed.length} title="Show every state" onClick={() => setCollapsed([])}>All states</button></>}{drawn?.legend.numbered && <button type="button" className="icon-button legend-toggle" aria-pressed={legendOpen} aria-label="Connection legend" title="Connection legend" onClick={() => setLegendOpen(open => !open)}><Icon name="library" size={16} /></button>}<ExportDialog machine={machine} svg={svg} /></div>{actions}</div>
    {settings}
    <div className="graph-stage"><div id="graph" ref={graph} className={`graph-canvas ${addingState ? 'adding-state' : ''}`} onClick={event => {
      if (!addingState || !svg || (event.target as Element).closest('.node, .edge, .cluster, [data-graph-editor]')) return;
      const point = svg.createSVGPoint(); point.x = event.clientX; point.y = event.clientY;
      const local = point.matrixTransform(svg.getScreenCTM()!.inverse()); onCanvas?.({x: local.x, y: local.y});
    }} onKeyDown={event => {
      if (!addingState || !svg || event.key !== 'Enter' || event.target !== event.currentTarget) return;
      event.preventDefault();
      const bounds = event.currentTarget.getBoundingClientRect(), point = svg.createSVGPoint();
      point.x = bounds.left + bounds.width / 2; point.y = bounds.top + bounds.height / 2;
      const local = point.matrixTransform(svg.getScreenCTM()!.inverse()); onCanvas?.({x: local.x, y: local.y});
    }} tabIndex={0} aria-label="Rendered machine diagram" aria-describedby="graph-help" />
      {svg && inlineEditor && editorPosition && <div ref={editorLayer} data-inline-editor="true" data-graph-editor="true" className={`graph-editor-layer ${draggingEditor ? 'dragging-editor' : ''}`} style={{left: editorPosition.x, top: editorPosition.y}}
        onKeyDown={event => {if (event.key !== 'Escape' && !event.ctrlKey && !event.metaKey) event.stopPropagation();}} onClick={event => event.stopPropagation()}>
        <button ref={editorHandle} type="button" className="graph-editor-handle" aria-label="Move graph editor" title="Drag to move · Arrow keys move when focused"
          onPointerDown={event => {
            if (event.button !== 0 || !activeEditor.current) return;
            event.preventDefault(); event.stopPropagation();
            event.currentTarget.focus({preventScroll: true});
            const offset = editorOffsets.current.get(activeEditor.current.key) || {x: 0, y: 0};
            editorDrag.current = {pointerId: event.pointerId, x: event.clientX, y: event.clientY, offset};
            event.currentTarget.setPointerCapture(event.pointerId); setDraggingEditor(true);
          }} onLostPointerCapture={event => stopEditorDrag(event.currentTarget)}
          onKeyDown={event => {
            const distance = event.shiftKey ? 40 : 10;
            const directions: Record<string, [number, number]> = {ArrowLeft: [-distance, 0], ArrowRight: [distance, 0], ArrowUp: [0, -distance], ArrowDown: [0, distance]};
            const direction = directions[event.key];
            if (direction) {event.preventDefault(); event.stopPropagation(); moveEditor(...direction);}
          }}><Icon name="grip" size={14} /><span>{inlineEditor.anchor.state ? 'State' : inlineEditor.anchor.from ? 'Transition' : inlineEditor.anchor.group !== undefined ? (inlineEditor.anchor.group ? 'Group' : 'New group') : 'New state'}</span></button>
        <div className="graph-inline-editor">{inlineEditor.content}</div>
      </div>}
      {svg && drawn?.legend.numbered && legendOpen && <aside className="graph-connections" aria-label="Connection legend" data-graph-editor="true" onWheel={event => event.stopPropagation()}>
        <h3>Connections</h3>
        <ol>{drawn.legend.entries.map(entry => {
          const id = `#${entry.id}`;
          return <li key={entry.number}><button type="button"
            onMouseEnter={() => svg.querySelector(id)?.classList.add('legend-hover')}
            onMouseLeave={() => svg.querySelector(id)?.classList.remove('legend-hover')}
            onFocus={() => svg.querySelector(id)?.classList.add('legend-hover')}
            onBlur={() => svg.querySelector(id)?.classList.remove('legend-hover')}
            onClick={() => {
              const edge = svg.querySelector<SVGGraphicsElement>(id);
              if (edge) {const point = centerInSvg(svg, edge.querySelector<SVGGraphicsElement>('text') || edge); navigation.current?.reveal(point.x, point.y);}
              if (entry.id.startsWith('edge_')) onEdge?.(entry.from, entry.to);
            }}>
            <b>{entry.number}</b><span>{entry.from} → {entry.to}</span>
            {entry.rules.map((rule, index) => <code key={index}>{rule}</code>)}
          </button></li>;
        })}</ol>
      </aside>}
      {!svg && <div className="graph-empty">{!machine && machineIssue ? <><h3>This machine cannot be shown</h3><p className="machine-issue" role="alert"><span className="issue-label">Machine</span>{machineIssue}</p></> : <><span className="empty-graph"><i>q₀</i><span>→</span><i>q₁</i><span>→</span><i>q₂</i></span><h3>{renderError ? 'Unable to render diagram' : rendering ? 'Drawing your machine…' : 'Everything starts with a state.'}</h3><p>{renderError || (rendering ? 'Arranging states and transitions.' : 'Choose a machine from your library or import a YAML file to explore its transitions.')}</p>{!machine && <span className="empty-hint"><Icon name="library" size={14} />Your machine library is on the left</span>}</>}</div>}

    </div>
    <div className={`graph-footer${machine && machineIssue ? ' has-issue' : ''}`}><div className="graph-footer-copy">{machine && machineIssue && <p className="machine-issue" role="alert"><span className="issue-label">Machine</span>{machineIssue}</p>}<span id="graph-help">{help || <>Scroll to zoom <span>·</span> Middle drag to pan <span>·</span> Focus graph for WASD / arrows</>}</span></div><span className="graph-legend"><i />State <i className="legend-group" />Group <i />Accept state</span></div>
  </section>;
}
