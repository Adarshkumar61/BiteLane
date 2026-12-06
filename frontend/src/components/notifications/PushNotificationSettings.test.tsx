import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { PushNotificationSettings } from '@/components/notifications/PushNotificationSettings'
import {
  fetchPushStatus,
  registerPushSubscription,
  revokePushSubscriptions,
} from '@/lib/api'

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    fetchPushStatus: vi.fn(),
    registerPushSubscription: vi.fn(),
    revokePushSubscriptions: vi.fn(),
  }
})

function renderPushSettings(context: 'customer' | 'restaurant' | 'account' = 'customer') {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <PushNotificationSettings context={context} />
    </QueryClientProvider>,
  )
}

describe('PushNotificationSettings', () => {
  beforeEach(() => {
    vi.mocked(fetchPushStatus).mockResolvedValue({
      push_configured: true,
      vapid_public_key: 'BTestVapidPublicKey',
      active_subscription_count: 0,
    })
    vi.mocked(registerPushSubscription).mockResolvedValue({
      id: 'sub-1',
      is_active: true,
      content_encoding: 'aes128gcm',
      created_at: '2026-12-05T10:00:00.000Z',
      last_seen_at: '2026-12-05T10:00:00.000Z',
    })
    vi.mocked(revokePushSubscriptions).mockResolvedValue({ revoked_count: 1 })
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('requests permission only on click and registers device subscription', async () => {
    const mockNotification: {
      permission: NotificationPermission
      requestPermission: ReturnType<typeof vi.fn>
    } = {
      permission: 'default',
      requestPermission: vi.fn(async () => {
        mockNotification.permission = 'granted'
        return 'granted' as NotificationPermission
      }),
    }
    const p256dh = new Uint8Array([4, ...Array(64).fill(1)]).buffer
    const auth = new Uint8Array(Array(16).fill(2)).buffer
    let currentSub: {
      endpoint: string
      getKey: (name: 'p256dh' | 'auth') => ArrayBuffer
      unsubscribe: () => Promise<boolean>
    } | null = null

    const pushManager = {
      getSubscription: vi.fn(async () => currentSub),
      subscribe: vi.fn(async () => {
        currentSub = {
          endpoint: 'https://fcm.googleapis.com/fcm/send/browser-1',
          getKey: (name) => (name === 'p256dh' ? p256dh : auth),
          unsubscribe: vi.fn(async () => {
            currentSub = null
            return true
          }),
        }
        return currentSub
      }),
    }

    vi.stubGlobal('PushManager', function PushManager() {})
    vi.stubGlobal('Notification', mockNotification)
    Object.defineProperty(window.navigator, 'serviceWorker', {
      configurable: true,
      value: {
        getRegistration: vi.fn(async () => ({ pushManager })),
        ready: Promise.resolve({ pushManager }),
      },
    })

    renderPushSettings('restaurant')

    const button = await screen.findByRole('button', { name: 'Enable notifications' })
    expect(mockNotification.requestPermission).not.toHaveBeenCalled()

    await userEvent.click(button)

    await waitFor(() => {
      expect(mockNotification.requestPermission).toHaveBeenCalledTimes(1)
      expect(registerPushSubscription).toHaveBeenCalledWith(
        expect.objectContaining({
          endpoint: 'https://fcm.googleapis.com/fcm/send/browser-1',
          content_encoding: 'aes128gcm',
        }),
      )
    })

    expect(
      await screen.findByRole('button', { name: 'Turn off on this device' }),
    ).toBeInTheDocument()
  })

  it('shows blocked permission message when browser permission is denied', async () => {
    vi.stubGlobal('PushManager', function PushManager() {})
    vi.stubGlobal('Notification', {
      permission: 'denied',
      requestPermission: vi.fn(),
    })
    Object.defineProperty(window.navigator, 'serviceWorker', {
      configurable: true,
      value: {
        getRegistration: vi.fn(async () => undefined),
        ready: Promise.resolve({ pushManager: { getSubscription: vi.fn() } }),
      },
    })

    renderPushSettings('customer')

    expect(
      await screen.findByText(/Notifications are blocked for this site/i),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: 'Enable notifications' }),
    ).not.toBeInTheDocument()
  })

  it('shows honest iOS Home Screen instructions when not standalone on iOS', async () => {
    vi.stubGlobal('PushManager', undefined)
    Object.defineProperty(window.navigator, 'userAgent', {
      configurable: true,
      value: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)',
    })

    renderPushSettings('customer')

    expect(
      await screen.findByText(/Add to Home Screen/i),
    ).toBeInTheDocument()
  })

  it('unsubscribes and re-subscribes when existing subscription VAPID key does not match server key', async () => {
    const staleKey = new Uint8Array([4, ...Array(64).fill(9)]).buffer
    const freshKey = new Uint8Array([4, ...Array(64).fill(1)]).buffer
    const auth = new Uint8Array(Array(16).fill(2)).buffer
    const staleUnsubscribe = vi.fn(async () => true)
    const staleSub = {
      endpoint: 'https://fcm.googleapis.com/fcm/send/old-device',
      options: { applicationServerKey: staleKey },
      getKey: (name: 'p256dh' | 'auth') => (name === 'p256dh' ? staleKey : auth),
      unsubscribe: staleUnsubscribe,
    }
    const freshSub = {
      endpoint: 'https://fcm.googleapis.com/fcm/send/rotated-device',
      options: { applicationServerKey: freshKey },
      getKey: (name: 'p256dh' | 'auth') => (name === 'p256dh' ? freshKey : auth),
      unsubscribe: vi.fn(async () => true),
    }

    let currentSub: typeof staleSub | typeof freshSub = staleSub
    const pushManager = {
      getSubscription: vi.fn(async () => currentSub),
      subscribe: vi.fn(async () => {
        currentSub = freshSub
        return freshSub
      }),
    }

    vi.stubGlobal('PushManager', function PushManager() {})
    vi.stubGlobal('Notification', {
      permission: 'granted',
      requestPermission: vi.fn(async () => 'granted' as NotificationPermission),
    })
    Object.defineProperty(window.navigator, 'serviceWorker', {
      configurable: true,
      value: {
        getRegistration: vi.fn(async () => ({ pushManager })),
        ready: Promise.resolve({ pushManager }),
      },
    })

    renderPushSettings('customer')

    const turnOffButton = await screen.findByRole('button', {
      name: 'Turn off on this device',
    })
    expect(turnOffButton).toBeInTheDocument()

    // Simulate user disabling then re-enabling after VAPID key rotation, or direct re-subscribe via helper.
    const { subscribeCurrentDevicePush } = await import('@/lib/notifications')
    const newSubPayload = await subscribeCurrentDevicePush('BTestVapidPublicKey')
    expect(staleUnsubscribe).toHaveBeenCalledTimes(1)
    expect(pushManager.subscribe).toHaveBeenCalledTimes(1)
    expect(newSubPayload.status).toBe('subscribed')
    expect(registerPushSubscription).toHaveBeenCalledWith(
      expect.objectContaining({
        endpoint: 'https://fcm.googleapis.com/fcm/send/rotated-device',
      }),
    )
  })

  it('shows offline error message instead of subscribing when offline', async () => {
    const pushManager = {
      getSubscription: vi.fn(async () => null),
      subscribe: vi.fn(),
    }
    vi.stubGlobal('PushManager', function PushManager() {})
    vi.stubGlobal('Notification', {
      permission: 'granted',
      requestPermission: vi.fn(),
    })
    Object.defineProperty(window.navigator, 'onLine', {
      configurable: true,
      value: false,
    })
    Object.defineProperty(window.navigator, 'serviceWorker', {
      configurable: true,
      value: {
        getRegistration: vi.fn(async () => ({ pushManager })),
        ready: Promise.resolve({ pushManager }),
      },
    })

    try {
      renderPushSettings('customer')
      const enableButton = await screen.findByRole('button', {
        name: 'Enable notifications',
      })
      await userEvent.click(enableButton)
      expect(await screen.findByText(/appear to be offline/i)).toBeInTheDocument()
      expect(pushManager.subscribe).not.toHaveBeenCalled()
    } finally {
      Object.defineProperty(window.navigator, 'onLine', {
        configurable: true,
        value: true,
      })
    }
  })
})
