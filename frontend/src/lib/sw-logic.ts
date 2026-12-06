export type NormalizedPushPayload = {
  event_id: string | null
  event_type: string | null
  order_id: string | null
  order_number: string | null
  title: string
  body: string
  url: string
  tag: string
}

const DEFAULT_FALLBACK_URL = '/orders'
const ALLOWED_ROUTE_PREFIXES = ['/orders', '/restaurants', '/app']

export function isSameOriginUrl(rawUrl: string, origin: string): boolean {
  try {
    return new URL(rawUrl).origin === origin
  } catch {
    return false
  }
}

export function sanitizeNotificationPath(rawUrl: unknown, origin: string): string {
  if (typeof rawUrl !== 'string') {
    return DEFAULT_FALLBACK_URL
  }
  const trimmed = rawUrl.trim()
  if (!trimmed || trimmed.startsWith('//')) {
    return DEFAULT_FALLBACK_URL
  }

  let parsed: URL
  try {
    parsed = trimmed.startsWith('/')
      ? new URL(trimmed, origin)
      : new URL(trimmed)
  } catch {
    return DEFAULT_FALLBACK_URL
  }

  if (parsed.origin !== origin) {
    return DEFAULT_FALLBACK_URL
  }

  const normalized = `${parsed.pathname}${parsed.search}${parsed.hash}`
  if (
    parsed.pathname === '/' ||
    ALLOWED_ROUTE_PREFIXES.some(
      (prefix) =>
        parsed.pathname === prefix || parsed.pathname.startsWith(`${prefix}/`),
    )
  ) {
    return normalized
  }

  return DEFAULT_FALLBACK_URL
}

function asOptionalText(value: unknown, maxLength: number): string | null {
  if (typeof value !== 'string') {
    return null
  }
  const trimmed = value.trim()
  if (!trimmed) {
    return null
  }
  return trimmed.slice(0, maxLength)
}

export function parsePushPayload(
  rawText: string | null | undefined,
  origin: string,
): NormalizedPushPayload {
  const fallback: NormalizedPushPayload = {
    event_id: null,
    event_type: null,
    order_id: null,
    order_number: null,
    title: 'BiteLane order update',
    body: 'Open BiteLane to view your latest order status.',
    url: DEFAULT_FALLBACK_URL,
    tag: 'bitelane-order-update',
  }

  if (!rawText) {
    return fallback
  }

  let parsed: unknown
  try {
    parsed = JSON.parse(rawText)
  } catch {
    return fallback
  }

  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return fallback
  }

  const record = parsed as Record<string, unknown>
  const eventId = asOptionalText(record.event_id, 128)
  const eventType = asOptionalText(record.event_type, 64)
  const orderId = asOptionalText(record.order_id, 128)
  const orderNumber = asOptionalText(record.order_number, 64)
  const title = asOptionalText(record.title, 120) ?? fallback.title
  const body = asOptionalText(record.body, 240) ?? fallback.body
  const url = sanitizeNotificationPath(record.url, origin)
  const defaultTag =
    orderId !== null
      ? `bitelane-${eventType ?? 'order'}-${orderId}`
      : fallback.tag
  const tag = asOptionalText(record.tag, 128) ?? defaultTag

  return {
    event_id: eventId,
    event_type: eventType,
    order_id: orderId,
    order_number: orderNumber,
    title,
    body,
    url,
    tag,
  }
}
