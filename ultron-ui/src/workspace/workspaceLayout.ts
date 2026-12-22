import type { TrackedHand } from '../entity/liveSignals.ts'
import { mapHand } from '../entity/handParticles.ts'

/* =========================================================
   WORKSPACE LAYOUT (G5)
   Where the holographic panels are, and how your hands move
   them while workspace focus is on. Pure logic, no DOM:

   - pinch a panel (thumb and index tips together) to grab it;
   - move your hand to move it;
   - bring your hand nearer the camera to pull the panel closer
     (bigger), or further away to push it back (smaller);
   - let go with a quick flick to put it away; it comes back
     the next time you enter focus.

   Positions are screen fractions (0..1, x right, y down) of
   the panel's centre. The pinch point is mapped exactly as
   HoloHands draws the hand, so it is where you see your fingers.
   ========================================================= */

export const PANEL_IDS = ['task', 'transcript', 'vitals', 'clock'] as const
export type PanelId = (typeof PANEL_IDS)[number]

/** Panel size at scale 1, in screen fractions (the CSS uses the same 24vw × 22vh). */
export const PANEL_W = 0.24
export const PANEL_H = 0.22

export const GRAB_PINCH = 0.28 // thumb-index distance (palm sizes) that grabs ...
export const RELEASE_PINCH = 0.4 // ... and that lets go (hysteresis, so a shaky pinch holds)
export const FLICK_SPEED = 2.2 // screen widths per second at release that puts a panel away
export const MIN_SCALE = 0.6
export const MAX_SCALE = 1.6
const VELOCITY_SMOOTH = 0.5

export type Panel = { x: number; y: number; scale: number; hidden: boolean }
export type Layout = Record<PanelId, Panel>

export const DEFAULT_LAYOUT: Layout = {
  task: { x: 0.17, y: 0.27, scale: 1, hidden: false },
  transcript: { x: 0.17, y: 0.73, scale: 1, hidden: false },
  vitals: { x: 0.83, y: 0.27, scale: 1, hidden: false },
  clock: { x: 0.83, y: 0.73, scale: 1, hidden: false },
}

type Grab = {
  panel: PanelId
  dx: number // panel centre minus pinch point at grab time
  dy: number
  size0: number // palm size at grab time
  scale0: number
  home: { x: number; y: number } // where the panel was, so a put-away panel returns there
  x: number // last pinch point and time, for the flick speed
  y: number
  t: number
  vx: number
  vy: number
}

export type Workspace = {
  layout: Layout
  /** Back to front: the last panel grabbed is drawn on top. */
  order: PanelId[]
  grabs: Partial<Record<TrackedHand['side'], Grab>>
  focus: boolean
}

export function createWorkspace(layout: Layout = DEFAULT_LAYOUT): Workspace {
  return { layout: cloneLayout(layout), order: [...PANEL_IDS], grabs: {}, focus: false }
}

function cloneLayout(layout: Layout): Layout {
  const out = {} as Layout
  for (const id of PANEL_IDS) out[id] = { ...layout[id] }
  return out
}

const clamp = (value: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, value))

/** Midpoint of the thumb and index tips, in screen fractions, as HoloHands draws them. */
export function pinchPoint(points: TrackedHand['points'], screenAspect: number, cameraAspect: number): [number, number] {
  const mapped = mapHand(points, { halfWidth: screenAspect, halfHeight: 1 }, cameraAspect)
  const x = (mapped[4][0] + mapped[8][0]) / 2
  const y = (mapped[4][1] + mapped[8][1]) / 2
  return [0.5 + x / (2 * screenAspect), 0.5 - y / 2]
}

/** Palm size in the picture (wrist to middle knuckle): bigger means nearer the camera. */
export function palmSize(points: TrackedHand['points'], cameraAspect: number) {
  const [w, m] = [points[0], points[9]]
  return Math.hypot((m[0] - w[0]) * cameraAspect, m[1] - w[1])
}

/** The top-most visible panel under a screen point, or null. */
export function panelAt(ws: Workspace, x: number, y: number): PanelId | null {
  for (let i = ws.order.length - 1; i >= 0; i--) {
    const id = ws.order[i]
    const p = ws.layout[id]
    if (p.hidden) continue
    if (Math.abs(x - p.x) <= (PANEL_W * p.scale) / 2 && Math.abs(y - p.y) <= (PANEL_H * p.scale) / 2) return id
  }
  return null
}

export type StepInput = {
  hands: readonly TrackedHand[]
  focus: boolean
  now: number // seconds
  screenAspect: number
  cameraAspect: number
}

/**
 * Advance one frame. Returns true when a panel was let go (the layout is
 * worth saving). Nothing moves unless workspace focus is on.
 */
export function step(ws: Workspace, input: StepInput): boolean {
  if (input.focus && !ws.focus) {
    // Entering focus brings back every panel that was put away.
    for (const id of PANEL_IDS) ws.layout[id].hidden = false
  }
  ws.focus = input.focus
  let released = false
  if (!input.focus) {
    released = Object.keys(ws.grabs).length > 0
    ws.grabs = {}
    return released
  }

  const seen = new Set<TrackedHand['side']>()
  for (const hand of input.hands) {
    if (hand.points.length < 21 || seen.has(hand.side)) continue
    seen.add(hand.side)
    const [x, y] = pinchPoint(hand.points, input.screenAspect, input.cameraAspect)
    const grab = ws.grabs[hand.side]

    if (!grab) {
      if (hand.pinch > GRAB_PINCH) continue
      const id = panelAt(ws, x, y)
      if (!id || Object.values(ws.grabs).some((g) => g?.panel === id)) continue
      const p = ws.layout[id]
      ws.grabs[hand.side] = {
        panel: id, dx: p.x - x, dy: p.y - y, size0: palmSize(hand.points, input.cameraAspect), scale0: p.scale,
        home: { x: p.x, y: p.y }, x, y, t: input.now, vx: 0, vy: 0,
      }
      ws.order = [...ws.order.filter((o) => o !== id), id]
      continue
    }

    const dt = input.now - grab.t
    if (dt > 0) {
      grab.vx = grab.vx * VELOCITY_SMOOTH + ((x - grab.x) / dt) * (1 - VELOCITY_SMOOTH)
      grab.vy = grab.vy * VELOCITY_SMOOTH + ((y - grab.y) / dt) * (1 - VELOCITY_SMOOTH)
    }
    grab.x = x
    grab.y = y
    grab.t = input.now
    const p = ws.layout[grab.panel]

    if (hand.pinch >= RELEASE_PINCH) {
      if (Math.hypot(grab.vx, grab.vy) >= FLICK_SPEED) {
        p.hidden = true
        p.x = grab.home.x
        p.y = grab.home.y
      }
      delete ws.grabs[hand.side]
      released = true
      continue
    }

    p.x = clamp(x + grab.dx, 0, 1)
    p.y = clamp(y + grab.dy, 0, 1)
    const size = palmSize(hand.points, input.cameraAspect)
    if (grab.size0 > 0) p.scale = clamp(grab.scale0 * (size / grab.size0), MIN_SCALE, MAX_SCALE)
  }

  // A hand that left the picture lets go where it was (no flick).
  for (const side of Object.keys(ws.grabs) as TrackedHand['side'][]) {
    if (!seen.has(side)) {
      delete ws.grabs[side]
      released = true
    }
  }
  return released
}

/** Which panel each hand holds, for highlighting. */
export function heldPanels(ws: Workspace): Set<PanelId> {
  return new Set(Object.values(ws.grabs).map((g) => g!.panel))
}

/* ---------- saving ---------- */

export const STORAGE_KEY = 'ultron.workspace.layout'

/** Read a saved layout; anything missing or malformed falls back to the default. */
export function parseLayout(text: string | null): Layout {
  const layout = cloneLayout(DEFAULT_LAYOUT)
  if (!text) return layout
  let data: unknown
  try {
    data = JSON.parse(text)
  } catch {
    return layout
  }
  if (!data || typeof data !== 'object') return layout
  for (const id of PANEL_IDS) {
    const p = (data as Record<string, unknown>)[id] as Record<string, unknown> | undefined
    if (!p || typeof p !== 'object') continue
    const { x, y, scale } = p
    if ([x, y, scale].every((v) => typeof v === 'number' && Number.isFinite(v))) {
      layout[id] = {
        x: clamp(x as number, 0, 1), y: clamp(y as number, 0, 1),
        scale: clamp(scale as number, MIN_SCALE, MAX_SCALE), hidden: false,
      }
    }
  }
  return layout
}

/** Positions and sizes only: put-away panels always come back. */
export function serializeLayout(layout: Layout): string {
  const out: Record<string, { x: number; y: number; scale: number }> = {}
  for (const id of PANEL_IDS) {
    const { x, y, scale } = layout[id]
    out[id] = { x: Math.round(x * 1000) / 1000, y: Math.round(y * 1000) / 1000, scale: Math.round(scale * 100) / 100 }
  }
  return JSON.stringify(out)
}
