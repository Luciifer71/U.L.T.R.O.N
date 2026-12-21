import { describe, test } from 'node:test'
import assert from 'node:assert/strict'
import type { TrackedHand } from '../src/entity/liveSignals.ts'
import {
  createWorkspace, DEFAULT_LAYOUT, heldPanels, MAX_SCALE, palmSize, panelAt, parseLayout, pinchPoint, serializeLayout, step,
  type Workspace,
} from '../src/workspace/workspaceLayout.ts'

const REACH = 0.94 // as in handParticles: the palm centre spans this share of the screen
const SCREEN = 16 / 9
const CAMERA = 16 / 9

/**
 * A hand whose thumb and index tips meet at its palm centre, so its pinch point
 * lands at screen fraction (fx, fy). `size` is the palm size (nearer = bigger).
 */
function hand(fx: number, fy: number, pinch: number, size = 0.2, side: TrackedHand['side'] = 'Right'): TrackedHand {
  const cx = 0.5 + (fx - 0.5) / REACH
  const cy = 0.5 + (fy - 0.5) / REACH
  const points = Array.from({ length: 21 }, (): [number, number, number] => [cx, cy, 0])
  points[0] = [cx, cy + size / 2, 0]
  points[9] = [cx, cy - size / 2, 0]
  points[5] = [cx - 0.05, cy, 0]
  points[13] = [cx + 0.05, cy, 0]
  return { side, pose: 'pinch', engaged: true, pinch, points }
}

function frame(ws: Workspace, hands: TrackedHand[], now: number, focus = true) {
  return step(ws, { hands, focus, now, screenAspect: SCREEN, cameraAspect: CAMERA })
}

const task = DEFAULT_LAYOUT.task

describe('workspace layout', () => {
  test('the pinch point is where the hand is drawn', () => {
    const [x, y] = pinchPoint(hand(0.3, 0.6, 0.1).points, SCREEN, CAMERA)
    assert.ok(Math.abs(x - 0.3) < 1e-9 && Math.abs(y - 0.6) < 1e-9)
    assert.ok(Math.abs(palmSize(hand(0.3, 0.6, 0.1, 0.25).points, CAMERA) - 0.25) < 1e-9)
  })

  test('hit-testing finds the panel under the point, top-most first', () => {
    const ws = createWorkspace()
    assert.equal(panelAt(ws, task.x, task.y), 'task')
    assert.equal(panelAt(ws, 0.5, 0.5), null)
    ws.layout.clock = { ...ws.layout.task }
    assert.equal(panelAt(ws, task.x, task.y), 'clock') // clock is later in the order
    ws.layout.clock.hidden = true
    assert.equal(panelAt(ws, task.x, task.y), 'task')
  })

  test('nothing moves outside workspace focus', () => {
    const ws = createWorkspace()
    frame(ws, [hand(task.x, task.y, 0.1)], 0, false)
    frame(ws, [hand(0.5, 0.5, 0.1)], 0.1, false)
    assert.deepEqual(ws.layout.task, task)
    assert.equal(heldPanels(ws).size, 0)
  })

  test('pinch grabs a panel, it follows the hand, and opening lets go', () => {
    const ws = createWorkspace()
    frame(ws, [hand(task.x + 0.02, task.y, 0.1)], 0)
    assert.deepEqual([...heldPanels(ws)], ['task'])
    assert.equal(ws.order.at(-1), 'task')
    let t = 0
    for (let x = task.x + 0.02; x <= 0.5; x += 0.01) frame(ws, [hand(x, task.y + 0.1, 0.1)], (t += 1 / 30))
    assert.ok(Math.abs(ws.layout.task.x - 0.48) < 0.011, `x ${ws.layout.task.x}`)
    assert.ok(Math.abs(ws.layout.task.y - (task.y + 0.1)) < 1e-9)
    // Hold still, then open: a slow release keeps the panel where it is.
    for (let i = 0; i < 5; i++) frame(ws, [hand(0.5, task.y + 0.1, 0.1)], (t += 1 / 30))
    assert.equal(frame(ws, [hand(0.5, task.y + 0.1, 0.5)], (t += 1 / 30)), true)
    assert.equal(heldPanels(ws).size, 0)
    assert.equal(ws.layout.task.hidden, false)
    assert.ok(Math.abs(ws.layout.task.x - 0.48) < 0.011)
  })

  test('a pinch in empty space or an open hand grabs nothing', () => {
    const ws = createWorkspace()
    frame(ws, [hand(0.5, 0.5, 0.1)], 0)
    frame(ws, [hand(task.x, task.y, 0.35)], 0.1) // between grab and release: not a grab
    assert.equal(heldPanels(ws).size, 0)
  })

  test('a shaky pinch keeps holding (hysteresis)', () => {
    const ws = createWorkspace()
    frame(ws, [hand(task.x, task.y, 0.1)], 0)
    frame(ws, [hand(task.x, task.y, 0.35)], 0.05)
    assert.deepEqual([...heldPanels(ws)], ['task'])
  })

  test('hand nearer the camera pulls the panel closer, further pushes it back', () => {
    const ws = createWorkspace()
    frame(ws, [hand(task.x, task.y, 0.1, 0.2)], 0)
    frame(ws, [hand(task.x, task.y, 0.1, 0.25)], 0.05)
    assert.ok(Math.abs(ws.layout.task.scale - 1.25) < 1e-9)
    frame(ws, [hand(task.x, task.y, 0.1, 0.15)], 0.1)
    assert.ok(Math.abs(ws.layout.task.scale - 0.75) < 1e-9)
    frame(ws, [hand(task.x, task.y, 0.1, 0.8)], 0.15)
    assert.equal(ws.layout.task.scale, MAX_SCALE)
  })

  test('a flick puts the panel away and the next focus brings it back home', () => {
    const ws = createWorkspace()
    let t = 0
    frame(ws, [hand(task.x, task.y, 0.1)], t)
    for (let i = 1; i <= 4; i++) frame(ws, [hand(task.x + i * 0.1, task.y, 0.1)], (t += 1 / 30)) // 3 screens/s
    frame(ws, [hand(task.x + 0.5, task.y, 0.6)], (t += 1 / 30))
    assert.equal(ws.layout.task.hidden, true)
    assert.equal(panelAt(ws, task.x, task.y), null)
    frame(ws, [], (t += 1), false)
    frame(ws, [], (t += 1), true)
    assert.deepEqual(ws.layout.task, task)
  })

  test('both hands can hold different panels, never the same one', () => {
    const ws = createWorkspace()
    const vitals = DEFAULT_LAYOUT.vitals
    frame(ws, [hand(task.x, task.y, 0.1, 0.2, 'Right'), hand(vitals.x, vitals.y, 0.1, 0.2, 'Left')], 0)
    assert.deepEqual([...heldPanels(ws)].sort(), ['task', 'vitals'])
    const other = createWorkspace()
    frame(other, [hand(task.x, task.y, 0.1, 0.2, 'Right'), hand(task.x, task.y, 0.1, 0.2, 'Left')], 0)
    assert.equal(Object.keys(other.grabs).length, 1)
  })

  test('a hand that leaves the picture or focus ending lets go', () => {
    const ws = createWorkspace()
    frame(ws, [hand(task.x, task.y, 0.1)], 0)
    assert.equal(frame(ws, [], 0.05), true)
    assert.equal(heldPanels(ws).size, 0)
    frame(ws, [hand(task.x, task.y, 0.1)], 0.1)
    assert.equal(frame(ws, [hand(task.x, task.y, 0.1)], 0.15, false), true)
    assert.equal(heldPanels(ws).size, 0)
  })

  test('the layout saves and loads, ignoring bad data', () => {
    const ws = createWorkspace()
    ws.layout.task = { x: 0.4, y: 0.5, scale: 1.3, hidden: true }
    const loaded = parseLayout(serializeLayout(ws.layout))
    assert.deepEqual(loaded.task, { x: 0.4, y: 0.5, scale: 1.3, hidden: false })
    assert.deepEqual(loaded.clock, DEFAULT_LAYOUT.clock)
    assert.deepEqual(parseLayout(null), DEFAULT_LAYOUT)
    assert.deepEqual(parseLayout('not json'), DEFAULT_LAYOUT)
    const bad = parseLayout(JSON.stringify({ task: { x: 'a', y: 0, scale: 1 }, clock: { x: 9, y: -1, scale: 99 } }))
    assert.deepEqual(bad.task, DEFAULT_LAYOUT.task)
    assert.deepEqual(bad.clock, { x: 1, y: 0, scale: MAX_SCALE, hidden: false })
  })
})
