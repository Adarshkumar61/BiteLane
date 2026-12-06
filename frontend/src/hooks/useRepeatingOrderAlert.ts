import { useCallback, useEffect, useRef, useState } from 'react'

const DEFAULT_MUTE_STORAGE_KEY = 'bitelane:restaurant-alert-muted'
const ALERT_INTERVAL_MS = 4_000

function readStoredMutePreference(storageKey: string): boolean {
  try {
    return window.localStorage.getItem(storageKey) === 'true'
  } catch {
    return false
  }
}

function writeStoredMutePreference(storageKey: string, muted: boolean): void {
  try {
    window.localStorage.setItem(storageKey, muted ? 'true' : 'false')
  } catch {
    // Ignore storage quota or private-browsing failures.
  }
}

function getAudioContextConstructor(): typeof AudioContext | null {
  if (typeof window === 'undefined') {
    return null
  }
  const win = window as unknown as {
    AudioContext?: typeof AudioContext
    webkitAudioContext?: typeof AudioContext
  }
  return win.AudioContext ?? win.webkitAudioContext ?? null
}

async function playKitchenChime(
  audioContextRef: { current: AudioContext | null },
): Promise<'played' | 'blocked' | 'unsupported'> {
  const AudioCtx = getAudioContextConstructor()
  if (!AudioCtx) {
    return 'unsupported'
  }

  let ctx = audioContextRef.current
  if (!ctx) {
    ctx = new AudioCtx()
    audioContextRef.current = ctx
  }

  if (ctx.state === 'suspended') {
    try {
      await ctx.resume()
    } catch {
      return 'blocked'
    }
  }
  if (ctx.state !== 'running') {
    return 'blocked'
  }

  const now = ctx.currentTime
  const tones = [
    { frequency: 587.33, startOffset: 0, duration: 0.14 },
    { frequency: 880.0, startOffset: 0.16, duration: 0.18 },
  ]
  for (const tone of tones) {
    const oscillator = ctx.createOscillator()
    const gain = ctx.createGain()
    oscillator.type = 'sine'
    oscillator.frequency.setValueAtTime(tone.frequency, now + tone.startOffset)

    gain.gain.setValueAtTime(0.001, now + tone.startOffset)
    gain.gain.exponentialRampToValueAtTime(0.14, now + tone.startOffset + 0.02)
    gain.gain.exponentialRampToValueAtTime(
      0.001,
      now + tone.startOffset + tone.duration,
    )

    oscillator.connect(gain)
    gain.connect(ctx.destination)
    oscillator.start(now + tone.startOffset)
    oscillator.stop(now + tone.startOffset + tone.duration + 0.02)
  }

  return 'played'
}

export type RepeatingOrderAlertState = {
  muted: boolean
  autoplayBlocked: boolean
  audioSupported: boolean
  isAlerting: boolean
  toggleMute: () => void
  enableAndPlaySound: () => void
}

export function useRepeatingOrderAlert({
  pendingCount,
  storageKey = DEFAULT_MUTE_STORAGE_KEY,
}: {
  pendingCount: number
  storageKey?: string
}): RepeatingOrderAlertState {
  const [muted, setMuted] = useState<boolean>(() =>
    readStoredMutePreference(storageKey),
  )
  const [autoplayBlocked, setAutoplayBlocked] = useState(false)
  const audioContextRef = useRef<AudioContext | null>(null)
  const audioSupported = Boolean(getAudioContextConstructor())

  const triggerChime = useCallback(async () => {
    const outcome = await playKitchenChime(audioContextRef)
    if (outcome === 'blocked') {
      setAutoplayBlocked(true)
    } else if (outcome === 'played') {
      setAutoplayBlocked(false)
    }
  }, [])

  useEffect(() => {
    if (pendingCount <= 0 || muted || !audioSupported) {
      return
    }

    void triggerChime()
    const intervalId = window.setInterval(() => {
      void triggerChime()
    }, ALERT_INTERVAL_MS)

    return () => {
      window.clearInterval(intervalId)
    }
  }, [pendingCount, muted, audioSupported, triggerChime])

  useEffect(() => {
    return () => {
      const ctx = audioContextRef.current
      audioContextRef.current = null
      if (ctx && typeof ctx.close === 'function') {
        void ctx.close().catch(() => {})
      }
    }
  }, [])

  const toggleMute = useCallback(() => {
    setMuted((current) => {
      const next = !current
      writeStoredMutePreference(storageKey, next)
      return next
    })
  }, [storageKey])

  const enableAndPlaySound = useCallback(() => {
    setMuted(false)
    writeStoredMutePreference(storageKey, false)
    void triggerChime()
  }, [storageKey, triggerChime])

  return {
    muted,
    autoplayBlocked,
    audioSupported,
    isAlerting: pendingCount > 0 && !muted && !autoplayBlocked,
    toggleMute,
    enableAndPlaySound,
  }
}
