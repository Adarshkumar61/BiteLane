import { useCallback, useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useOptionalAuth } from '@/auth/AuthContext'
import { Button } from '@/components/ui/Button'
import { fetchPushStatus } from '@/lib/api'
import { env } from '@/lib/env'
import {
  getActiveBrowserPushSubscription,
  getPushCapabilities,
  subscribeCurrentDevicePush,
  unsubscribeCurrentDevicePush,
  type PushCapabilities,
} from '@/lib/notifications'

type PushNotificationSettingsProps = {
  context: 'customer' | 'restaurant' | 'account'
}

export function PushNotificationSettings({ context }: PushNotificationSettingsProps) {
  const auth = useOptionalAuth()
  const userId = auth?.session?.user.id ?? 'anonymous'
  const queryClient = useQueryClient()
  const [capabilities, setCapabilities] = useState<PushCapabilities>(() =>
    getPushCapabilities(),
  )
  const [hasDeviceSubscription, setHasDeviceSubscription] = useState<boolean>(false)
  const [busy, setBusy] = useState(false)
  const [statusMessage, setStatusMessage] = useState<string | null>(null)
  const [errorMessage, setErrorMessage] = useState<string | null>(null)

  const pushStatusQuery = useQuery({
    queryKey: ['push', 'status', userId],
    queryFn: ({ signal }) => fetchPushStatus({ signal }),
    staleTime: 30_000,
    retry: false,
  })

  const refreshBrowserState = useCallback(async () => {
    setCapabilities(getPushCapabilities())
    try {
      const existing = await getActiveBrowserPushSubscription()
      setHasDeviceSubscription(Boolean(existing))
    } catch {
      setHasDeviceSubscription(false)
    }
  }, [])

  useEffect(() => {
    let active = true
    void getActiveBrowserPushSubscription()
      .then((existing) => {
        if (active) {
          setHasDeviceSubscription(Boolean(existing))
        }
      })
      .catch(() => {
        if (active) {
          setHasDeviceSubscription(false)
        }
      })
    return () => {
      active = false
    }
  }, [])

  const vapidPublicKey =
    pushStatusQuery.data?.vapid_public_key || env.vapidPublicKey || ''
  const serverPushReady = Boolean(
    pushStatusQuery.data?.push_configured && vapidPublicKey,
  )

  async function handleEnablePush() {
    if (busy || !vapidPublicKey) {
      return
    }
    if (typeof navigator !== 'undefined' && navigator.onLine === false) {
      setErrorMessage(
        'You appear to be offline. Reconnect to the internet before enabling notifications.',
      )
      setStatusMessage(null)
      return
    }
    setBusy(true)
    setErrorMessage(null)
    setStatusMessage(null)
    try {
      const result = await subscribeCurrentDevicePush(vapidPublicKey)
      await refreshBrowserState()
      await queryClient.invalidateQueries({ queryKey: ['push', 'status', userId] })
      if (result.status === 'subscribed') {
        setStatusMessage('Push notifications are active on this device.')
      } else if (result.status === 'denied') {
        setErrorMessage(
          'Notifications are blocked in your browser site settings. Allow notifications there to enable alerts.',
        )
      } else {
        setStatusMessage('Notification permission request was dismissed.')
      }
    } catch (caught: unknown) {
      setErrorMessage(
        caught instanceof Error
          ? caught.message
          : 'Could not enable push notifications on this device.',
      )
    } finally {
      setBusy(false)
    }
  }

  async function handleDisablePush() {
    if (busy) {
      return
    }
    setBusy(true)
    setErrorMessage(null)
    setStatusMessage(null)
    try {
      await unsubscribeCurrentDevicePush()
      await refreshBrowserState()
      await queryClient.invalidateQueries({ queryKey: ['push', 'status', userId] })
      setStatusMessage('Push notifications turned off for this browser.')
    } catch (caught: unknown) {
      setErrorMessage(
        caught instanceof Error
          ? caught.message
          : 'Could not turn off push notifications right now.',
      )
    } finally {
      setBusy(false)
    }
  }

  const descriptionText =
    context === 'restaurant'
      ? 'Get browser alerts when a new paid order arrives even if this orders tab is in the background.'
      : context === 'customer'
        ? 'Get a browser alert as soon as the restaurant marks your order ready for pickup.'
        : 'Control background browser notifications on this device for order updates.'

  return (
    <section
      className="rounded-2xl border border-line bg-card p-5"
      aria-label="Browser push notifications"
    >
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="max-w-xl">
          <h2 className="font-display text-lg font-semibold text-ink">
            Browser push notifications
          </h2>
          <p className="mt-1 text-sm text-ink-muted">{descriptionText}</p>
        </div>

        {capabilities.supported &&
        serverPushReady &&
        capabilities.permission !== 'denied' ? (
          hasDeviceSubscription && capabilities.permission === 'granted' ? (
            <Button
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={() => void handleDisablePush()}
            >
              {busy ? 'Updating…' : 'Turn off on this device'}
            </Button>
          ) : (
            <Button
              type="button"
              disabled={busy}
              onClick={() => void handleEnablePush()}
            >
              {busy ? 'Enabling…' : 'Enable notifications'}
            </Button>
          )
        ) : null}
      </div>

      {capabilities.requiresIosHomeScreenInstall ? (
        <p className="mt-3 text-xs text-ink-muted" role="note">
          On iPhone or iPad, tap Share and choose Add to Home Screen, then open BiteLane from your Home Screen icon before enabling notifications.
        </p>
      ) : !capabilities.supported ? (
        <p className="mt-3 text-xs text-ink-muted">
          This browser or context does not support Web Push notifications. Live order updates still refresh while this page is open.
        </p>
      ) : pushStatusQuery.isPending ? (
        <p className="mt-3 text-xs text-ink-muted">
          Checking notification configuration…
        </p>
      ) : pushStatusQuery.isError ? (
        <p className="mt-3 text-xs text-ink-muted">
          Push notification settings are temporarily unavailable.
        </p>
      ) : !serverPushReady ? (
        <p className="mt-3 text-xs text-ink-muted">
          Background push alerts are not configured on this server yet.
        </p>
      ) : capabilities.permission === 'denied' ? (
        <p className="mt-3 text-xs text-red-700">
          Notifications are blocked for this site in your browser settings. Allow notifications in site permissions to re-enable them.
        </p>
      ) : hasDeviceSubscription && capabilities.permission === 'granted' ? (
        <p className="mt-3 text-xs font-medium text-sage">
          Enabled on this device ({pushStatusQuery.data?.active_subscription_count ?? 1} active subscription(s) on your account).
        </p>
      ) : null}

      {statusMessage ? (
        <p className="mt-2 text-xs text-sage" role="status">
          {statusMessage}
        </p>
      ) : null}
      {errorMessage ? (
        <p className="mt-2 text-xs text-red-700" role="alert">
          {errorMessage}
        </p>
      ) : null}
    </section>
  )
}
