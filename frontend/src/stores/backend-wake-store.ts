import { create } from 'zustand'

type BackendWakeState = {
  isWaking: boolean
  setWaking: (waking: boolean) => void
  reset: () => void
}

export const useBackendWakeStore = create<BackendWakeState>((set) => ({
  isWaking: false,
  setWaking: (waking) => set({ isWaking: waking }),
  reset: () => set({ isWaking: false }),
}))

let activeSlowRequests = 0

export function trackColdStartRequest<T>(promise: Promise<T>): Promise<T> {
  if (typeof window === 'undefined') {
    return promise
  }
  let markedSlow = false
  const timer = window.setTimeout(() => {
    markedSlow = true
    activeSlowRequests += 1
    useBackendWakeStore.getState().setWaking(true)
  }, 4000)

  return promise.finally(() => {
    window.clearTimeout(timer)
    if (markedSlow) {
      activeSlowRequests = Math.max(0, activeSlowRequests - 1)
      if (activeSlowRequests === 0) {
        useBackendWakeStore.getState().setWaking(false)
      }
    }
  })
}
