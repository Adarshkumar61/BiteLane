import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { supabase } from '@/lib/supabase'
import type { MenuRealtimeEventPayload, PublicRestaurantMenu } from '@/types'

export type MenuRealtimeConnectionState =
  | 'connected'
  | 'connecting'
  | 'reconnecting'
  | 'disconnected'
  | 'unavailable'

type UseMenuRealtimeOptions = {
  restaurantSlug: string | null | undefined
  enabled?: boolean
  onEvent?: (payload?: MenuRealtimeEventPayload) => void
}

const MAX_SEEN_EVENT_IDS = 200

function applyMenuPatch(
  existing: PublicRestaurantMenu | undefined,
  payload: MenuRealtimeEventPayload,
): { menu: PublicRestaurantMenu | undefined; needsRefetch: boolean } {
  if (!existing) {
    return { menu: existing, needsRefetch: false }
  }
  let updatedRestaurant = existing.restaurant
  if (
    typeof payload.is_open_now === 'boolean' ||
    payload.next_open_at !== undefined
  ) {
    updatedRestaurant = {
      ...existing.restaurant,
      ...(typeof payload.is_open_now === 'boolean'
        ? { is_open_now: payload.is_open_now }
        : {}),
      ...(payload.next_open_at !== undefined
        ? { next_open_at: payload.next_open_at }
        : {}),
    }
  }

  if (!payload.item_id || typeof payload.is_available !== 'boolean') {
    if (updatedRestaurant === existing.restaurant) {
      return { menu: existing, needsRefetch: true }
    }
    return {
      menu: {
        ...existing,
        restaurant: updatedRestaurant,
      },
      needsRefetch: false,
    }
  }

  let matchedItem = false
  const categories = existing.categories.map((category) => ({
    ...category,
    items: category.items.map((item) => {
      if (item.id === payload.item_id) {
        matchedItem = true
        return { ...item, is_available: payload.is_available as boolean }
      }
      return item
    }),
  }))

  const uncategorizedItems = existing.uncategorized_items.map((item) => {
    if (item.id === payload.item_id) {
      matchedItem = true
      return { ...item, is_available: payload.is_available as boolean }
    }
    return item
  })

  if (!matchedItem && updatedRestaurant === existing.restaurant) {
    return { menu: existing, needsRefetch: true }
  }
  return {
    menu: {
      restaurant: updatedRestaurant,
      categories,
      uncategorized_items: uncategorizedItems,
    },
    needsRefetch: !matchedItem,
  }
}

export function useMenuRealtime({
  restaurantSlug,
  enabled = true,
  onEvent,
}: UseMenuRealtimeOptions): MenuRealtimeConnectionState {
  const client = supabase
  const queryClient = useQueryClient()
  const activeTopic =
    client && enabled && restaurantSlug ? `menu:${restaurantSlug}` : null

  const [socketState, setSocketState] = useState<{
    topic: string
    status: Exclude<MenuRealtimeConnectionState, 'unavailable'>
  } | null>(null)

  const onEventRef = useRef(onEvent)
  const seenEventIdsRef = useRef<Set<string>>(new Set())
  const hasSubscribedOnceRef = useRef(false)

  useEffect(() => {
    onEventRef.current = onEvent
  }, [onEvent])

  useEffect(() => {
    if (!client || !activeTopic || !restaurantSlug) {
      hasSubscribedOnceRef.current = false
      return
    }

    let cancelled = false
    hasSubscribedOnceRef.current = false

    const channel = client.channel(activeTopic, {
      config: { private: true },
    })

    const refreshMenuQueries = () => {
      void queryClient.invalidateQueries({
        queryKey: ['public-restaurant', restaurantSlug],
      })
      void queryClient.invalidateQueries({
        queryKey: ['public-restaurant', 'checkout', restaurantSlug],
      })
      void queryClient.invalidateQueries({
        queryKey: ['public-restaurants'],
      })
    }

    const handleBroadcast = (eventType: string) => (message: unknown) => {
      if (cancelled) {
        return
      }
      const payload = (message as { payload?: MenuRealtimeEventPayload })?.payload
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

      let needsRefetch = eventType !== 'menu.availability_updated'
      if (payload) {
        queryClient.setQueryData<PublicRestaurantMenu>(
          ['public-restaurant', restaurantSlug, 'full'],
          (current) => {
            const patched = applyMenuPatch(current, payload)
            if (patched.needsRefetch) {
              needsRefetch = true
            }
            return patched.menu
          },
        )
        queryClient.setQueryData<PublicRestaurantMenu>(
          ['public-restaurant', 'checkout', restaurantSlug],
          (current) => {
            const patched = applyMenuPatch(current, payload)
            if (patched.needsRefetch) {
              needsRefetch = true
            }
            return patched.menu
          },
        )
      }
      onEventRef.current?.(payload)
      if (needsRefetch) {
        refreshMenuQueries()
      }
    }

    channel.on('broadcast', { event: 'menu.availability_updated' }, handleBroadcast('menu.availability_updated'))
    channel.on('broadcast', { event: 'menu.updated' }, handleBroadcast('menu.updated'))

    channel.subscribe((status) => {
      if (cancelled) {
        return
      }
      if (status === 'SUBSCRIBED') {
        const isReconnect = hasSubscribedOnceRef.current
        hasSubscribedOnceRef.current = true
        setSocketState({ topic: activeTopic, status: 'connected' })
        if (isReconnect) {
          onEventRef.current?.(undefined)
          refreshMenuQueries()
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
  }, [client, activeTopic, restaurantSlug, queryClient])

  useEffect(() => {
    if (
      !activeTopic ||
      !restaurantSlug ||
      !socketState ||
      socketState.topic !== activeTopic ||
      (socketState.status !== 'reconnecting' && socketState.status !== 'disconnected')
    ) {
      return
    }
    const timerId = window.setInterval(() => {
      onEventRef.current?.(undefined)
      void queryClient.invalidateQueries({
        queryKey: ['public-restaurant', restaurantSlug],
      })
      void queryClient.invalidateQueries({
        queryKey: ['public-restaurant', 'checkout', restaurantSlug],
      })
    }, 5_000)
    return () => {
      window.clearInterval(timerId)
    }
  }, [activeTopic, restaurantSlug, socketState, queryClient])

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
