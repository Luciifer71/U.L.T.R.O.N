import { describe, test } from 'node:test'
import assert from 'node:assert/strict'
import { hologram, hologramSource, isHologramKey, parseHologram } from '../src/entity/hologram.ts'

const W = 1920
const H = 1080
const VIEW = H / 3 // each view is a third of the shorter side

// The centre of each view, and the screen direction that is "outward" for it.
const VIEWS = {
  above: { centre: [W / 2, H / 2 - VIEW], out: [0, -1] },
  below: { centre: [W / 2, H / 2 + VIEW], out: [0, 1] },
  left: { centre: [W / 2 - VIEW, H / 2], out: [-1, 0] },
  right: { centre: [W / 2 + VIEW, H / 2], out: [1, 0] },
} as const

/** Source pixel (in the normal image) for a point `along` outward and `across` sideways in a view. */
function source(name: keyof typeof VIEWS, along: number, across: number): [number, number] {
  const { centre, out } = VIEWS[name]
  const side = [-out[1], out[0]] // outward turned a quarter
  const x = centre[0] + (out[0] * along + side[0] * across) * VIEW
  const y = centre[1] + (out[1] * along + side[1] * across) * VIEW
  const uv = hologramSource(x, y, W, H)
  assert.ok(uv, `inside the ${name} view`)
  return [uv[0] * W, uv[1] * H]
}

describe('hologram layout', () => {
  test('four views in a cross around a black centre; the rest is black', () => {
    assert.equal(hologramSource(W / 2, H / 2, W, H), null, 'the centre square is where the pyramid tip sits')
    for (const [x, y] of [[10, 10], [W - 10, H - 10], [W / 2 + VIEW, H / 2 + VIEW], [5, H / 2], [W - 5, H / 2]]) {
      assert.equal(hologramSource(x, y, W, H), null, `(${x}, ${y}) stays black`)
    }
    for (const name of Object.keys(VIEWS) as (keyof typeof VIEWS)[]) {
      const [x, y] = source(name, 0, 0)
      assert.ok(Math.abs(x - W / 2) < 1e-6 && Math.abs(y - H / 2) < 1e-6, `${name}: its centre shows the entity's centre`)
    }
  })

  test('each view shows the whole centre square of the normal image', () => {
    for (const name of Object.keys(VIEWS) as (keyof typeof VIEWS)[]) {
      const corners = [source(name, 0.49, 0.49), source(name, -0.49, -0.49)]
      for (const [x, y] of corners) {
        assert.ok(Math.abs(Math.abs(x - W / 2) - 0.49 * H) < 1e-6, `${name}: reaches across the square`)
        assert.ok(Math.abs(Math.abs(y - H / 2) - 0.49 * H) < 1e-6, `${name}: reaches up and down the square`)
      }
    }
  })

  test("every view has the image's top facing outward", () => {
    for (const name of Object.keys(VIEWS) as (keyof typeof VIEWS)[]) {
      const [, outer] = source(name, 0.4, 0)
      const [, inner] = source(name, -0.4, 0)
      assert.ok(outer < H / 2 && inner > H / 2, `${name}: outward edge shows the top of the image`)
    }
  })

  test('every view is mirrored (the glass mirrors it back)', () => {
    for (const name of Object.keys(VIEWS) as (keyof typeof VIEWS)[]) {
      // Looking outward from the centre, "across" positive is to the right on screen for
      // the view below; a mirrored copy turns that the other way round relative to the image.
      const o = source(name, 0, 0)
      const a = source(name, 0.3, 0) // toward the image top
      const b = source(name, 0, 0.3)
      const cross = (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
      const screenCross = (() => {
        const { out } = VIEWS[name]
        const side = [-out[1], out[0]]
        return out[0] * side[1] - out[1] * side[0]
      })()
      assert.ok(Math.sign(cross) === -Math.sign(screenCross), `${name}: handedness is flipped`)
    }
  })

  test('a portrait screen uses its width', () => {
    const uv = hologramSource(540, 960 + 360, 1080, 1920)
    assert.deepEqual(uv?.map((v) => Math.round(v * 1000) / 1000), [0.5, 0.5])
    assert.equal(hologramSource(540, 960 + 900, 1080, 1920), null)
  })
})

describe('switching hologram mode', () => {
  test('?hologram=1 turns it on from the start', () => {
    assert.equal(parseHologram('?hologram=1'), true)
    assert.equal(parseHologram('?hologram=true&maxFps=30'), true)
    assert.equal(parseHologram('?hologram=0'), false)
    assert.equal(parseHologram(''), false)
  })

  test('H switches it, but not while typing or with a modifier', () => {
    assert.equal(isHologramKey({ key: 'h' }), true)
    assert.equal(isHologramKey({ key: 'H', targetTag: 'body' }), true)
    assert.equal(isHologramKey({ key: 'h', targetTag: 'INPUT' }), false)
    assert.equal(isHologramKey({ key: 'h', targetTag: 'textarea' }), false)
    assert.equal(isHologramKey({ key: 'h', editable: true }), false)
    assert.equal(isHologramKey({ key: 'h', ctrlKey: true }), false)
    assert.equal(isHologramKey({ key: 'j' }), false)
  })

  test('the store tells its listeners', () => {
    const seen: boolean[] = []
    const stop = hologram.subscribe(() => seen.push(hologram.on))
    hologram.set(false)
    hologram.toggle()
    hologram.toggle()
    hologram.set(false)
    stop()
    hologram.toggle()
    assert.deepEqual(seen, [true, false])
    hologram.set(false)
  })
})
