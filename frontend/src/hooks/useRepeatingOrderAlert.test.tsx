import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useRepeatingOrderAlert } from '@/hooks/useRepeatingOrderAlert'

describe('useRepeatingOrderAlert', () => {
  const createdContexts: Array<{
    state: AudioContextState
    resume: ReturnType<typeof vi.fn>
    close: ReturnType<typeof vi.fn>
    oscillatorCount: number
  }> = []

  beforeEach(() => {
    vi.useFakeTimers()
    window.localStorage.clear()
    createdContexts.length = 0

    class MockAudioContext {
      state: AudioContextState = 'running'
      currentTime = 0
      destination = {}
      oscillatorCount = 0
      resume = vi.fn().mockImplementation(async () => {
        this.state = 'running'
      })
      close = vi.fn().mockResolvedValue(undefined)

      constructor() {
        const record = this as unknown as (typeof createdContexts)[number]
        createdContexts.push(record)
      }

      createOscillator() {
        this.oscillatorCount += 1
        return {
          type: 'sine',
          frequency: { setValueAtTime: vi.fn() },
          connect: vi.fn(),
          start: vi.fn(),
          stop: vi.fn(),
        }
      }

      createGain() {
        return {
          gain: {
            setValueAtTime: vi.fn(),
            exponentialRampToValueAtTime: vi.fn(),
          },
          connect: vi.fn(),
        }
      }
    }

    vi.stubGlobal('AudioContext', MockAudioContext)
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('repeats chimes while pending orders exist, stops at zero, and persists mute preference', async () => {
    const { result, rerender, unmount } = renderHook(
      ({ pendingCount }: { pendingCount: number }) =>
        useRepeatingOrderAlert({ pendingCount, storageKey: 'test-alert-mute' }),
      { initialProps: { pendingCount: 1 } },
    )

    await act(async () => {
      await Promise.resolve()
    })
    expect(createdContexts).toHaveLength(1)
    expect(createdContexts[0].oscillatorCount).toBe(2)

    await act(async () => {
      vi.advanceTimersByTime(4_000)
      await Promise.resolve()
    })
    expect(createdContexts[0].oscillatorCount).toBe(4)

    act(() => {
      result.current.toggleMute()
    })
    expect(result.current.muted).toBe(true)
    expect(window.localStorage.getItem('test-alert-mute')).toBe('true')

    await act(async () => {
      vi.advanceTimersByTime(8_000)
      await Promise.resolve()
    })
    expect(createdContexts[0].oscillatorCount).toBe(4)

    act(() => {
      result.current.toggleMute()
    })
    await act(async () => {
      await Promise.resolve()
    })
    expect(createdContexts[0].oscillatorCount).toBe(6)

    // Reaching zero pending orders stops interval immediately.
    rerender({ pendingCount: 0 })
    await act(async () => {
      vi.advanceTimersByTime(12_000)
      await Promise.resolve()
    })
    expect(createdContexts[0].oscillatorCount).toBe(6)

    unmount()
    expect(createdContexts[0].close).toHaveBeenCalledTimes(1)
  })
})
