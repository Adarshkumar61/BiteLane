import { describe, expect, it } from 'vitest'
import { isSameOriginUrl, parsePushPayload, sanitizeNotificationPath } from '@/lib/sw-logic'

const ORIGIN = 'https://bitelane.app'

describe('isSameOriginUrl', () => {
  it('matches exact origin and rejects prefix-spoofed origins', () => {
    expect(isSameOriginUrl('https://bitelane.app/orders/123', ORIGIN)).toBe(true)
    expect(isSameOriginUrl('https://bitelane.app.evil.com/orders', ORIGIN)).toBe(false)
    expect(isSameOriginUrl('http://bitelane.app/orders', ORIGIN)).toBe(false)
    expect(isSameOriginUrl('not-a-valid-url', ORIGIN)).toBe(false)
  })
})

describe('sanitizeNotificationPath', () => {
  it('accepts safe internal order and restaurant paths', () => {
    expect(sanitizeNotificationPath('/orders/abc-123', ORIGIN)).toBe('/orders/abc-123')
    expect(
      sanitizeNotificationPath('https://bitelane.app/restaurants/r-1/orders', ORIGIN),
    ).toBe('/restaurants/r-1/orders')
  })

  it('rejects external URLs, protocol-relative URLs, and javascript URIs', () => {
    expect(sanitizeNotificationPath('https://evil.example/phish', ORIGIN)).toBe('/orders')
    expect(sanitizeNotificationPath('//evil.example/phish', ORIGIN)).toBe('/orders')
    expect(sanitizeNotificationPath('javascript:alert(1)', ORIGIN)).toBe('/orders')
    expect(sanitizeNotificationPath('/unknown-admin', ORIGIN)).toBe('/orders')
    expect(sanitizeNotificationPath(null, ORIGIN)).toBe('/orders')
  })
})

describe('parsePushPayload', () => {
  it('parses valid push payload cleanly and preserves tag deduplication', () => {
    const parsed = parsePushPayload(
      JSON.stringify({
        event_id: 'evt-1',
        event_type: 'order.ready_for_pickup',
        order_id: 'ord-1',
        order_number: 'BL-777',
        title: 'Order BL-777 ready for pickup',
        body: 'Open BiteLane to view your four-digit pickup code.',
        url: '/orders/ord-1',
        tag: 'order-ready-ord-1',
      }),
      ORIGIN,
    )

    expect(parsed.title).toBe('Order BL-777 ready for pickup')
    expect(parsed.url).toBe('/orders/ord-1')
    expect(parsed.tag).toBe('order-ready-ord-1')
  })

  it('falls back safely on malformed JSON and strips unsafe redirects', () => {
    const malformed = parsePushPayload('{not-json', ORIGIN)
    expect(malformed.title).toBe('BiteLane order update')
    expect(malformed.url).toBe('/orders')

    const unsafeUrl = parsePushPayload(
      JSON.stringify({
        title: 'New order',
        body: 'Check now',
        url: 'https://attacker.test/steal',
      }),
      ORIGIN,
    )
    expect(unsafeUrl.url).toBe('/orders')
  })
})
