import { useEffect, useRef, useState } from 'react'
import { supabase } from '@/lib/supabase'
import type { OrderRealtimeEventPayload } from '@/types'

export type RealtimeConnectionState =
  | 'connected'
  | 'connecting'
  | 'reconnecting'
  | 'disconnected'
  | 'unavailable'

export type OrderRealtimeEventName =
  | 'order.paid'
  | 'order.accepted'
  | 'order.preparing'
  | 'order.ready_for_pickup'
  | 'order.completed'
  | 'order.rejected'
  | 'order.cancelled'

type UseOrderRealtimeOptions = {
  topic: string | null
  eventName: OrderRealtimeEventName | readonly OrderRealtimeEventName[]
  accessToken: string | null | undefined
  enabled?: boolean
  onEvent: (payload?: OrderRealtimeEventPayload) => void
}

const MAX_SEEN_EVENT_IDS = 200

export function useOrderRealtime({
  topic,
  eventName,
  accessToken,
  enabled = true,
  onEvent,
}: UseOrderRealtimeOptions): RealtimeConnectionState {
  const eventNamesKey: string =
    typeof eventName === 'string' ? eventName : eventName.join(',')
  const client = supabase
  const hasAccessToken = Boolean(accessToken)
  const activeTopic = client && enabled && hasAccessToken && topic ? topic : null

  const [socketState, setSocketState] = useState<{
    topic: string
    status: Exclude<RealtimeConnectionState, 'unavailable'>
  } | null>(null)

  const onEventRef = useRef(onEvent)
  const latestAccessTokenRef = useRef(accessToken)
  const seenEventIdsRef = useRef<Set<string>>(new Set())
  const hasSubscribedOnceRef = useRef(false)

  useEffect(() => {
    onEventRef.current = onEvent
  }, [onEvent])

  useEffect(() => {
    latestAccessTokenRef.current = accessToken
    if (client && accessToken) {
      void client.realtime.setAuth(accessToken)
    }
  }, [client, accessToken])

  useEffect(() => {
    if (!client || !activeTopic) {
      hasSubscribedOnceRef.current = false
      return
    }

    let cancelled = false
    hasSubscribedOnceRef.current = false

    if (latestAccessTokenRef.current) {
      void client.realtime.setAuth(latestAccessTokenRef.current)
    }

    const channel = client.channel(activeTopic, {
      config: { private: true },
    })

    const handleBroadcast = (message: unknown) => {
      if (cancelled) {
        return
      }
      const payload = (message as { payload?: OrderRealtimeEventPayload })?.payload
      const eventId = payload?.event_id
      if (eventId) {
        const seen = seenEventIdsRef.current
        if (seen.has(eventId)) {
          return
        }
        seen.add(eventId)
        if (seen.size > MAX_SEEN_EVENT_IDS) {
          const oldest = seen.values().next().value
          if (typeof oldest === 'string') {
            seen.delete(oldest)
          }
        }
      }
      onEventRef.current(payload)
    }

    for (const subscribedEvent of eventNamesKey.split(',').filter(Boolean)) {
      channel.on('broadcast', { event: subscribedEvent }, handleBroadcast)
    }

    channel
      .subscribe((status) => {
        if (cancelled) {
          return
        }
        if (status === 'SUBSCRIBED') {
          const isReconnect = hasSubscribedOnceRef.current
          hasSubscribedOnceRef.current = true
          setSocketState({ topic: activeTopic, status: 'connected' })
          if (isReconnect) {
            onEventRef.current(undefined)
          }
          return
        }
        if (status === 'CHANNEL_ERROR' || status === 'TIMED_OUT') {
          setSocketState({ topic: activeTopic, status: 'reconnecting' })
          return
        }
        if (status === 'CLOSED') {
          setSocketState({ topic: activeTopic, status: 'disconnected' })
        }
      })

    return () => {
      cancelled = true
      hasSubscribedOnceRef.current = false
      void client.removeChannel(channel)
    }
  }, [client, activeTopic, eventNamesKey])

  useEffect(() => {
    if (
      !activeTopic ||
      !socketState ||
      socketState.topic !== activeTopic ||
      (socketState.status !== 'reconnecting' && socketState.status !== 'disconnected')
    ) {
      return
    }
    const timerId = window.setInterval(() => {
      onEventRef.current(undefined)
    }, 5_000)
    return () => {
      window.clearInterval(timerId)
    }
  }, [activeTopic, socketState])

  if (!client) {
    return 'unavailable'
  }
  if (!activeTopic) {
    return 'disconnected'
  }
  if (socketState?.topic === activeTopic) {
    return socketState.status
  }
  return 'connecting'
}
