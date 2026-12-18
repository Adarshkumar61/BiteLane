import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useOrderRealtime } from '@/hooks/useOrderRealtime'

type BroadcastHandler = (message: { payload?: Record<string, unknown> }) => void
type StatusHandler = (status: string) => void

const mockState = vi.hoisted(() => ({
  channels: [] as Array<{
    topic: string
    config: Record<string, unknown> | undefined
    broadcastHandlers: Record<string, BroadcastHandler>
    statusHandler: StatusHandler | null
    unsubscribe: ReturnType<typeof vi.fn>
  }>,
  setAuth: vi.fn(),
  removeChannel: vi.fn(),
}))

vi.mock('@/lib/supabase', () => ({
  supabase: {
    realtime: {
      setAuth: (token: string) => {
        mockState.setAuth(token)
      },
    },
    channel: (topic: string, options?: { config?: Record<string, unknown> }) => {
      const record = {
        topic,
        config: options?.config,
        broadcastHandlers: {} as Record<string, BroadcastHandler>,
        statusHandler: null as StatusHandler | null,
        unsubscribe: vi.fn(),
      }
      mockState.channels.push(record)
      const builder = {
        on: (
          _type: string,
          filter: { event: string },
          callback: BroadcastHandler,
        ) => {
          record.broadcastHandlers[filter.event] = callback
          return builder
        },
        subscribe: (callback: StatusHandler) => {
          record.statusHandler = callback
          return record
        },
      }
      return builder
    },
    removeChannel: (channel: unknown) => {
      mockState.removeChannel(channel)
      return Promise.resolve('ok')
    },
  },
}))

describe('useOrderRealtime', () => {
  beforeEach(() => {
    mockState.channels.length = 0
    mockState.setAuth.mockReset()
    mockState.removeChannel.mockReset()
  })

  it('subscribes to private channel, sets JWT auth, dedupes event IDs, refetches on reconnect, and cleans up', () => {
    const onEvent = vi.fn()
    const { result, rerender, unmount } = renderHook(
      ({
        topic,
        token,
      }: {
        topic: string | null
        token: string | null
      }) =>
        useOrderRealtime({
          topic,
          eventName: 'order.paid',
          accessToken: token,
          enabled: true,
          onEvent,
        }),
      {
        initialProps: { topic: 'restaurant:r-1', token: 'jwt-1' },
      },
    )

    expect(mockState.setAuth).toHaveBeenCalledWith('jwt-1')
    expect(mockState.channels).toHaveLength(1)
    const ch1 = mockState.channels[0]
    expect(ch1.topic).toBe('restaurant:r-1')
    expect(ch1.config).toEqual({ private: true })
    expect(result.current).toBe('connecting')

    act(() => {
      ch1.statusHandler?.('SUBSCRIBED')
    })
    expect(result.current).toBe('connected')
    expect(onEvent).not.toHaveBeenCalled()

    // Duplicate event_id triggers only once.
    act(() => {
      ch1.broadcastHandlers['order.paid']({
        payload: { event_id: 'evt-1', order_id: 'ord-1' },
      })
      ch1.broadcastHandlers['order.paid']({
        payload: { event_id: 'evt-1', order_id: 'ord-1' },
      })
    })
    expect(onEvent).toHaveBeenCalledTimes(1)

    // Reconnect after error triggers resync invalidation once restored.
    act(() => {
      ch1.statusHandler?.('CHANNEL_ERROR')
    })
    expect(result.current).toBe('reconnecting')
    expect(onEvent).toHaveBeenCalledTimes(1)

    act(() => {
      ch1.statusHandler?.('SUBSCRIBED')
    })
    expect(result.current).toBe('connected')
    expect(onEvent).toHaveBeenCalledTimes(2)

    // Token refresh updates realtime JWT without recreating channel.
    rerender({ topic: 'restaurant:r-1', token: 'jwt-2' })
    expect(mockState.setAuth).toHaveBeenCalledWith('jwt-2')
    expect(mockState.channels).toHaveLength(1)

    // Switching restaurant removes previous channel and subscribes only to new restaurant.
    rerender({ topic: 'restaurant:r-2', token: 'jwt-2' })
    expect(mockState.removeChannel).toHaveBeenCalledTimes(1)
    expect(mockState.channels).toHaveLength(2)
    expect(mockState.channels[1].topic).toBe('restaurant:r-2')

    // Sign-out / unmount cleans up active channel.
    unmount()
    expect(mockState.removeChannel).toHaveBeenCalledTimes(2)
  })

  it('transitions CLOSED to disconnected and triggers periodic fallback resync while disconnected or reconnecting', () => {
    vi.useFakeTimers()
    try {
      const onEvent = vi.fn()
      const { result, unmount } = renderHook(() =>
        useOrderRealtime({
          topic: 'customer:u-1',
          eventName: 'order.ready_for_pickup',
          accessToken: 'jwt-1',
          enabled: true,
          onEvent,
        }),
      )

      const ch = mockState.channels[0]
      act(() => {
        ch.statusHandler?.('SUBSCRIBED')
      })
      expect(result.current).toBe('connected')
      expect(onEvent).not.toHaveBeenCalled()

      act(() => {
        ch.statusHandler?.('CLOSED')
      })
      expect(result.current).toBe('disconnected')
      expect(onEvent).not.toHaveBeenCalled()

      act(() => {
        vi.advanceTimersByTime(15_000)
      })
      expect(onEvent).toHaveBeenCalledTimes(1)
      expect(onEvent).toHaveBeenCalledWith(undefined)

      act(() => {
        ch.statusHandler?.('SUBSCRIBED')
      })
      expect(result.current).toBe('connected')
      expect(onEvent).toHaveBeenCalledTimes(2)

      act(() => {
        vi.advanceTimersByTime(30_000)
      })
      // Once connected again, periodic fallback polling stops (only reconnect sync fired).
      expect(onEvent).toHaveBeenCalledTimes(2)

      unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('subscribes to multiple customer events on one private channel and deduplicates across events', () => {
    const onEvent = vi.fn()
    const { unmount } = renderHook(() =>
      useOrderRealtime({
        topic: 'customer:u-1',
        eventName: ['order.ready_for_pickup', 'order.completed'],
        accessToken: 'jwt-1',
        enabled: true,
        onEvent,
      }),
    )

    const ch = mockState.channels[0]
    expect(Object.keys(ch.broadcastHandlers)).toEqual([
      'order.ready_for_pickup',
      'order.completed',
    ])

    act(() => {
      ch.statusHandler?.('SUBSCRIBED')
      ch.broadcastHandlers['order.ready_for_pickup']({
        payload: { event_id: 'evt-ready', order_id: 'ord-1' },
      })
      ch.broadcastHandlers['order.completed']({
        payload: { event_id: 'evt-done', order_id: 'ord-1', order_status: 'completed' },
      })
      ch.broadcastHandlers['order.completed']({
        payload: { event_id: 'evt-done', order_id: 'ord-1', order_status: 'completed' },
      })
    })

    expect(onEvent).toHaveBeenCalledTimes(2)
    expect(onEvent).toHaveBeenNthCalledWith(2, {
      event_id: 'evt-done',
      order_id: 'ord-1',
      order_status: 'completed',
    })

    unmount()
  })
})
