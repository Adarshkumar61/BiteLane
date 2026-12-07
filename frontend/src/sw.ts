/// <reference lib="webworker" />

import { CacheableResponsePlugin } from 'workbox-cacheable-response'
import { clientsClaim } from 'workbox-core'
import { ExpirationPlugin } from 'workbox-expiration'
import {
  cleanupOutdatedCaches,
  createHandlerBoundToURL,
  precacheAndRoute,
} from 'workbox-precaching'
import { NavigationRoute, registerRoute } from 'workbox-routing'
import { NetworkOnly, StaleWhileRevalidate } from 'workbox-strategies'
import {
  PUBLIC_IMAGE_CACHE_NAME,
  isPublicImageCacheCandidate,
  isSameOriginUrl,
  isSensitiveApiRequest,
  parsePushPayload,
  sanitizeNotificationPath,
} from './lib/sw-logic'

declare let self: ServiceWorkerGlobalScope & {
  __WB_MANIFEST: Array<{ url: string; revision: string | null }>
}

cleanupOutdatedCaches()
precacheAndRoute(self.__WB_MANIFEST)

// Preserve SPA navigation shell while never intercepting backend /api/ routes.
registerRoute(
  new NavigationRoute(createHandlerBoundToURL('/index.html'), {
    denylist: [/^\/api\//],
  }),
)

// Strictly bypass Cache Storage for all API, auth, payment, order, and non-GET requests.
registerRoute(
  ({ request, url }) =>
    isSensitiveApiRequest({
      url,
      method: request.method,
      hasAuthorizationHeader: request.headers.has('authorization'),
    }),
  new NetworkOnly(),
)

// Cache public unauthenticated images only (logo_url / menu image_url) with bounded expiry.
registerRoute(
  ({ request, url }) =>
    isPublicImageCacheCandidate({
      url,
      method: request.method,
      destination: request.destination,
      hasAuthorizationHeader: request.headers.has('authorization'),
    }),
  new StaleWhileRevalidate({
    cacheName: PUBLIC_IMAGE_CACHE_NAME,
    plugins: [
      new CacheableResponsePlugin({
        statuses: [0, 200],
      }),
      new ExpirationPlugin({
        maxEntries: 60,
        maxAgeSeconds: 7 * 24 * 60 * 60,
        purgeOnQuotaError: true,
      }),
    ],
  }),
)

self.addEventListener('message', (event) => {
  if (event.data && typeof event.data === 'object' && event.data.type === 'SKIP_WAITING') {
    void self.skipWaiting()
  }
})

self.addEventListener('install', () => {
  void self.skipWaiting()
})

clientsClaim()

self.addEventListener('push', (event) => {
  const payload = parsePushPayload(event.data?.text() ?? null, self.location.origin)
  event.waitUntil(
    self.registration.showNotification(payload.title, {
      body: payload.body,
      tag: payload.tag,
      icon: '/pwa-192x192.png',
      badge: '/pwa-192x192.png',
      data: {
        url: payload.url,
        eventId: payload.event_id,
        orderId: payload.order_id,
      },
    }),
  )
})

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const notificationData = (event.notification.data ?? {}) as { url?: unknown }
  const targetPath = sanitizeNotificationPath(notificationData.url, self.location.origin)
  const targetHref = new URL(targetPath, self.location.origin).href

  event.waitUntil(
    self.clients
      .matchAll({ type: 'window', includeUncontrolled: true })
      .then(async (windowClients) => {
        for (const client of windowClients) {
          if (isSameOriginUrl(client.url, self.location.origin)) {
            if ('navigate' in client && client.url !== targetHref) {
              try {
                await client.navigate(targetHref)
              } catch {
                // Ignore navigation refusal and still focus the existing window.
              }
            }
            if ('focus' in client) {
              return client.focus()
            }
          }
        }
        return self.clients.openWindow(targetHref)
      }),
  )
})
