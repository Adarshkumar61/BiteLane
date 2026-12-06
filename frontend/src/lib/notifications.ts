import { registerPushSubscription, revokePushSubscriptions } from '@/lib/api'
import type { PushSubscriptionSummary } from '@/types'

export type PushPermissionState = NotificationPermission | 'unsupported'

export type PushCapabilities = {
  supported: boolean
  permission: PushPermissionState
  isIos: boolean
  isStandalone: boolean
  requiresIosHomeScreenInstall: boolean
}

export type SubscribeDeviceResult =
  | { status: 'subscribed'; summary: PushSubscriptionSummary }
  | { status: 'denied' | 'dismissed' }

export function urlBase64ToUint8Array(base64Url: string): Uint8Array<ArrayBuffer> {
  const padding = '='.repeat((4 - (base64Url.length % 4)) % 4)
  const base64 = (base64Url + padding).replaceAll('-', '+').replaceAll('_', '/')
  const rawData = window.atob(base64)
  const outputBuffer = new ArrayBuffer(rawData.length)
  const output = new Uint8Array(outputBuffer)
  for (let index = 0; index < rawData.length; index += 1) {
    output[index] = rawData.charCodeAt(index)
  }
  return output
}

export function arrayBufferToBase64Url(buffer: ArrayBuffer | null): string | null {
  if (!buffer) {
    return null
  }
  const bytes = new Uint8Array(buffer)
  let binary = ''
  for (let index = 0; index < bytes.length; index += 1) {
    binary += String.fromCharCode(bytes[index])
  }
  return window
    .btoa(binary)
    .replaceAll('+', '-')
    .replaceAll('/', '_')
    .replace(/=+$/, '')
}

export function detectIsIos(): boolean {
  if (typeof navigator === 'undefined') {
    return false
  }
  const ua = navigator.userAgent || ''
  const isAppleMobile = /iPhone|iPad|iPod/i.test(ua)
  const isTouchMac =
    navigator.platform === 'MacIntel' && (navigator.maxTouchPoints ?? 0) > 1
  return isAppleMobile || isTouchMac
}

export function detectIsStandalone(): boolean {
  if (typeof window === 'undefined') {
    return false
  }
  const nav = navigator as Navigator & { standalone?: boolean }
  const displayModeStandalone =
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(display-mode: standalone)').matches
  return Boolean(displayModeStandalone || nav.standalone)
}

export function getPushCapabilities(): PushCapabilities {
  const hasWindow = typeof window !== 'undefined'
  const hasNavigator = typeof navigator !== 'undefined'
  const isIos = detectIsIos()
  const isStandalone = detectIsStandalone()
  const supported = Boolean(
    hasWindow &&
      hasNavigator &&
      'serviceWorker' in navigator &&
      'PushManager' in window &&
      'Notification' in window,
  )
  const permission: PushPermissionState =
    hasWindow && 'Notification' in window ? Notification.permission : 'unsupported'

  return {
    supported,
    permission,
    isIos,
    isStandalone,
    requiresIosHomeScreenInstall: isIos && !isStandalone,
  }
}

export async function getActiveBrowserPushSubscription(): Promise<PushSubscription | null> {
  if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) {
    return null
  }
  const registration = await navigator.serviceWorker.getRegistration()
  if (!registration || !('pushManager' in registration)) {
    return null
  }
  return registration.pushManager.getSubscription()
}

export async function subscribeCurrentDevicePush(
  vapidPublicKey: string,
): Promise<SubscribeDeviceResult> {
  if (!getPushCapabilities().supported) {
    throw new Error('Browser push notifications are not supported on this device.')
  }
  if (!vapidPublicKey.trim()) {
    throw new Error('Push notifications are not configured with a VAPID public key.')
  }

  let permission = Notification.permission
  if (permission === 'default') {
    permission = await Notification.requestPermission()
  }
  if (permission === 'denied') {
    return { status: 'denied' }
  }
  if (permission !== 'granted') {
    return { status: 'dismissed' }
  }

  if (typeof navigator !== 'undefined' && navigator.onLine === false) {
    throw new Error('You appear to be offline. Reconnect to the internet and try again.')
  }

  const registration = await navigator.serviceWorker.ready
  const expectedKeyBytes = urlBase64ToUint8Array(vapidPublicKey.trim())
  const sameApplicationServerKey = (
    existingKey: ArrayBuffer | null | undefined,
    expectedKey: Uint8Array,
  ): boolean => {
    if (!existingKey || existingKey.byteLength !== expectedKey.byteLength) {
      return false
    }
    const actualBytes = new Uint8Array(existingKey)
    for (let index = 0; index < actualBytes.length; index += 1) {
      if (actualBytes[index] !== expectedKey[index]) {
        return false
      }
    }
    return true
  }

  let subscription = await registration.pushManager.getSubscription()
  if (subscription) {
    const existingKey = subscription.options?.applicationServerKey
    if (existingKey && !sameApplicationServerKey(existingKey, expectedKeyBytes)) {
      await subscription.unsubscribe()
      subscription = null
    }
  }
  if (!subscription) {
    subscription = await registration.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: expectedKeyBytes,
    })
  }

  const p256dh = arrayBufferToBase64Url(subscription.getKey('p256dh'))
  const auth = arrayBufferToBase64Url(subscription.getKey('auth'))
  if (!subscription.endpoint || !p256dh || !auth) {
    throw new Error('Browser push subscription keys were incomplete.')
  }

  const summary = await registerPushSubscription({
    endpoint: subscription.endpoint,
    keys: { p256dh, auth },
    content_encoding: 'aes128gcm',
    user_agent: navigator.userAgent?.slice(0, 256) || null,
  })
  return { status: 'subscribed', summary }
}

export async function unsubscribeCurrentDevicePush(): Promise<boolean> {
  const subscription = await getActiveBrowserPushSubscription()
  if (!subscription) {
    return false
  }
  if (subscription.endpoint) {
    await revokePushSubscriptions({ endpoint: subscription.endpoint })
  }
  await subscription.unsubscribe()
  return true
}

export async function cleanupCurrentDevicePushOnSignOut(): Promise<void> {
  try {
    const subscription = await getActiveBrowserPushSubscription()
    if (!subscription) {
      return
    }
    const endpoint = subscription.endpoint
    if (endpoint) {
      try {
        await revokePushSubscriptions({ endpoint })
      } catch {
        // Sign-out must succeed even if offline or token already expired.
      }
    }
    try {
      await subscription.unsubscribe()
    } catch {
      // Ignore browser unsubscribe failures during sign-out cleanup.
    }
  } catch {
    // Never fail sign-out due to service worker/push errors.
  }
}
