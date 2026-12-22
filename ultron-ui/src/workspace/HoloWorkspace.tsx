import { useEffect, useMemo, useRef, useState } from 'react'
import './workspace.css'
import { liveSignals } from '../entity/liveSignals'
import type { OpsSnapshot, TranscriptEntry } from '../ops/useOps'
import {
  createWorkspace, heldPanels, PANEL_IDS, parseLayout, serializeLayout, step, STORAGE_KEY, type Layout, type PanelId,
} from './workspaceLayout'

/* =========================================================
   HOLO WORKSPACE (G5)
   Four see-through panels around the entity while gesture
   mode is on: current task, transcript, system vitals, clock.
   Hold the rock sign for 1 s to enter workspace focus, then
   pinch a panel to grab, move, pull closer, push back, or
   flick it away (see workspaceLayout.ts).

   Cost: nothing is mounted while gesture mode is off (one
   cheap check every 250 ms). While it is on, each frame only
   moves four small elements; the contents re-render once a
   second or when new data arrives. No backdrop blur, so the
   GPU does not re-blur the entity behind them.
   ========================================================= */

const MODE_POLL_MS = 250
const TICK_MS = 1000
const STEPS_SHOWN = 4
const LINES_SHOWN = 4

function loadLayout(): Layout {
  try {
    return parseLayout(window.localStorage.getItem(STORAGE_KEY))
  } catch {
    return parseLayout(null)
  }
}

function saveLayout(layout: Layout) {
  try {
    window.localStorage.setItem(STORAGE_KEY, serializeLayout(layout))
  } catch {
    /* Remembering the layout is optional. */
  }
}

/** Step state to a tone, as the Ops panel colours it. */
function tone(state: string) {
  if (['completed', 'verified'].includes(state)) return 'good'
  if (['failed', 'preflight_failed'].includes(state)) return 'bad'
  if (['cancelled', 'not_started'].includes(state)) return 'muted'
  return 'busy'
}

type Props = { snapshot: OpsSnapshot | null; transcript: TranscriptEntry[] }

export default function HoloWorkspace(props: Props) {
  const [on, setOn] = useState(() => liveSignals.state.gestureMode)

  useEffect(() => {
    const timer = window.setInterval(() => setOn(liveSignals.state.gestureMode), MODE_POLL_MS)
    return () => window.clearInterval(timer)
  }, [])

  return on ? <Workspace {...props} /> : null
}

function Workspace({ snapshot, transcript }: Props) {
  const ws = useMemo(() => createWorkspace(loadLayout()), [])
  const root = useRef<HTMLDivElement>(null)
  const panels = useRef<Partial<Record<PanelId, HTMLElement | null>>>({})
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), TICK_MS)
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => {
    let frame = 0
    const painted: Record<string, string> = {}
    const loop = () => {
      const s = liveSignals.state
      const released = step(ws, {
        hands: s.hands,
        focus: s.workspace,
        now: performance.now() / 1000,
        screenAspect: window.innerWidth / Math.max(1, window.innerHeight),
        cameraAspect: s.handsAspect,
      })
      if (released) saveLayout(ws.layout)

      const held = heldPanels(ws)
      const rootClass = `holo-workspace${ws.focus ? ' holo-workspace--focus' : ''}`
      if (root.current && painted.root !== rootClass) root.current.className = painted.root = rootClass
      for (const id of PANEL_IDS) {
        const el = panels.current[id]
        if (!el) continue
        const p = ws.layout[id]
        // Panels turn a little toward the centre, like a curved display.
        const style = `left:${(p.x * 100).toFixed(2)}%;top:${(p.y * 100).toFixed(2)}%;z-index:${ws.order.indexOf(id) + 1};`
          + `transform:translate(-50%,-50%) rotateY(${((0.5 - p.x) * 24).toFixed(1)}deg) scale(${p.scale.toFixed(3)})`
        const cls = `holo-panel${p.hidden ? ' holo-panel--away' : ''}${held.has(id) ? ' holo-panel--held' : ''}`
        if (painted[id] !== style) el.style.cssText = painted[id] = style
        if (painted[`${id}.class`] !== cls) el.className = painted[`${id}.class`] = cls
      }
      frame = window.requestAnimationFrame(loop)
    }
    frame = window.requestAnimationFrame(loop)
    return () => {
      window.cancelAnimationFrame(frame)
      if (Object.keys(ws.grabs).length) saveLayout(ws.layout)
    }
  }, [ws])

  const keep = (id: PanelId) => (el: HTMLElement | null) => {
    panels.current[id] = el
  }
  const task = snapshot?.current ?? null
  const lines = transcript.slice(-LINES_SHOWN)
  const date = new Date(now)
  const cpu = Math.round(liveSignals.state.cpu * 100)
  const memory = Math.round(liveSignals.state.memory * 100)

  return (
    <div ref={root} className="holo-workspace" aria-hidden="true">
      <section ref={keep('task')} className="holo-panel">
        <h3>Current task</h3>
        {task ? (
          <>
            <p className="holo-strong">{task.prompt}</p>
            <ul className="holo-steps">
              {task.steps.slice(-STEPS_SHOWN).map((s, i) => (
                <li key={`${i}-${s.name}`} className={`holo-step holo-step--${tone(s.state)}`}>{s.name}</li>
              ))}
            </ul>
          </>
        ) : (
          <p className="holo-dim">Idle</p>
        )}
      </section>

      <section ref={keep('transcript')} className="holo-panel">
        <h3>Transcript</h3>
        {lines.length === 0 ? (
          <p className="holo-dim">Nothing said yet</p>
        ) : (
          <ul className="holo-lines">
            {lines.map((line) => (
              <li key={line.id} className={`holo-line holo-line--${line.role}`}>{line.text}</li>
            ))}
          </ul>
        )}
      </section>

      <section ref={keep('vitals')} className="holo-panel">
        <h3>System</h3>
        <Gauge label="CPU" value={cpu} />
        <Gauge label="Memory" value={memory} />
      </section>

      <section ref={keep('clock')} className="holo-panel">
        <h3>Time</h3>
        <p className="holo-time">{date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</p>
        <p className="holo-dim">{date.toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long' })}</p>
      </section>

      <p className="holo-hint holo-hint--off">Hold the rock sign to reach in</p>
      <p className="holo-hint holo-hint--on">Workspace focus · pinch a panel</p>
    </div>
  )
}

function Gauge({ label, value }: { label: string; value: number }) {
  return (
    <div className="holo-gauge">
      <span>{label}</span>
      <span className="holo-bar"><span style={{ width: `${value}%` }} /></span>
      <span className="holo-value">{value}%</span>
    </div>
  )
}
