import { useEffect, useSyncExternalStore } from 'react'
import { hologram, isHologramKey } from './hologram'

/** Whether hologram mode is on; the component that passes `listen` also handles the H key. */
export function useHologram(listen = false): boolean {
  const on = useSyncExternalStore(hologram.subscribe, () => hologram.on)

  useEffect(() => {
    if (!listen) return
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null
      if (event.repeat || !isHologramKey({
        key: event.key, ctrlKey: event.ctrlKey, metaKey: event.metaKey, altKey: event.altKey,
        targetTag: target?.tagName, editable: target?.isContentEditable,
      })) return
      hologram.toggle()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [listen])

  useEffect(() => {
    if (!listen) return
    // A mouse pointer on the screen would show up in the glass too.
    document.body.style.cursor = on ? 'none' : ''
  }, [listen, on])

  return on
}
