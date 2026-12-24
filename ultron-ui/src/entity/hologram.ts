/* =========================================================
   HOLOGRAM OUTPUT MODE
   For a Pepper's-ghost pyramid laid on the screen: the entity
   is shown four times in a cross around a black centre square
   (where the pyramid's tip sits). Each copy has its top facing
   outward and is mirrored, because the glass reflects it.

   The scene is rendered once; the lens pass (EntityGlow) reads
   each screen pixel from the matching point of that one image,
   so the four views cost almost nothing extra.

   Turn it on with ?hologram=1 or the H key. Kept free of
   three.js and React so it can be unit tested with Node; the
   lens pass repeats hologramSource() in TSL.
   ========================================================= */

/**
 * Where the screen pixel (x, y) reads from, as a [u, v] screen fraction of the
 * normal (single) image, or null if it stays black. Pixels have y down.
 *
 * Each view is a square of a third of the shorter screen side, centred one view
 * above, below, left and right of the screen centre. It shows the centre square
 * of the normal image (side = the shorter screen side), turned so its top faces
 * outward and mirrored.
 */
export function hologramSource(x: number, y: number, width: number, height: number): [number, number] | null {
  const side = Math.min(width, height)
  const view = side / 3
  const dx = (x - width / 2) / view
  const dy = (y - height / 2) / view
  const ax = Math.abs(dx)
  const ay = Math.abs(dy)
  let rx: number
  let ry: number
  if (ay >= ax) {
    if (ax > 0.5 || ay < 0.5 || ay > 1.5) return null
    const sy = Math.sign(dy) // +1 the view below the centre, -1 the one above
    const qx = dx
    const qy = dy - sy
    rx = sy * qx
    ry = -sy * qy
  } else {
    if (ay > 0.5 || ax < 0.5 || ax > 1.5) return null
    const sx = Math.sign(dx) // +1 the view right of the centre, -1 the one left
    const qx = dx - sx
    const qy = dy
    rx = -sx * qy
    ry = -sx * qx
  }
  return [(width / 2 + rx * side) / width, (height / 2 + ry * side) / height]
}

/** Hologram mode is on from the start with ?hologram=1. */
export function parseHologram(search: string): boolean {
  const value = new URLSearchParams(search).get('hologram')
  return value === '1' || value === 'true'
}

export type KeyInfo = {
  key: string
  ctrlKey?: boolean
  metaKey?: boolean
  altKey?: boolean
  targetTag?: string // tag name of the focused element
  editable?: boolean // the focused element is contentEditable
}

/** H (without modifiers, and not while typing) switches hologram mode. */
export function isHologramKey(event: KeyInfo): boolean {
  if (event.key !== 'h' && event.key !== 'H') return false
  if (event.ctrlKey || event.metaKey || event.altKey || event.editable) return false
  const tag = (event.targetTag ?? '').toUpperCase()
  return tag !== 'INPUT' && tag !== 'TEXTAREA' && tag !== 'SELECT'
}

/* ---- a tiny store the renderer and the React tree both read --------------- */

let on = typeof window !== 'undefined' && parseHologram(window.location.search)
const listeners = new Set<() => void>()

export const hologram = {
  get on() {
    return on
  },
  set(value: boolean) {
    if (value === on) return
    on = value
    listeners.forEach((listener) => listener())
  },
  toggle() {
    hologram.set(!on)
  },
  subscribe(listener: () => void) {
    listeners.add(listener)
    return () => {
      listeners.delete(listener)
    }
  },
}
