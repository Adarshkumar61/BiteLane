import type { Profile } from '@/types'

const OAUTH_RETURN_PATH_KEY = 'bitelane:oauth-return-path'
const BLOCKED_AUTH_PATHS = new Set(['/login', '/signup', '/auth/callback', '/complete-profile'])

export function resolveAuthenticatedDestination(
  profile: Profile,
  returnPath = '/app',
): { path: string; preserveReturnPath: boolean } {
  const safeReturn = sanitizeAuthReturnPath(returnPath, '/app')
  if (profile.role === 'admin') {
    return {
      path: safeReturn === '/app' ? '/admin' : safeReturn,
      preserveReturnPath: false,
    }
  }
  if (profile.has_restaurant_access) {
    return {
      path: safeReturn === '/app' ? '/restaurants' : safeReturn,
      preserveReturnPath: false,
    }
  }
  if (profile.role === 'customer' && !profile.profile_completed) {
    return {
      path: '/complete-profile',
      preserveReturnPath: true,
    }
  }
  return {
    path: safeReturn,
    preserveReturnPath: false,
  }
}

export function sanitizeAuthReturnPath(
  rawPath: unknown,
  fallback = '/app',
): string {
  if (typeof rawPath !== 'string') {
    return fallback
  }
  const trimmed = rawPath.trim()
  if (!trimmed || !trimmed.startsWith('/') || trimmed.startsWith('//') || trimmed.startsWith('/\\')) {
    return fallback
  }

  try {
    const parsed = new URL(trimmed, 'https://bitelane.invalid')
    if (parsed.origin !== 'https://bitelane.invalid') {
      return fallback
    }
    if (BLOCKED_AUTH_PATHS.has(parsed.pathname)) {
      return fallback
    }
    return `${parsed.pathname}${parsed.search}${parsed.hash}`
  } catch {
    return fallback
  }
}

export function getReturnPathFromLocationState(
  state: unknown,
  fallback = '/app',
): string {
  if (typeof state !== 'object' || state === null || !('from' in state)) {
    return fallback
  }
  const from = state.from
  if (typeof from === 'string') {
    return sanitizeAuthReturnPath(from, fallback)
  }
  if (typeof from !== 'object' || from === null || !('pathname' in from)) {
    return fallback
  }
  const pathname = typeof from.pathname === 'string' ? from.pathname : ''
  const search = 'search' in from && typeof from.search === 'string' ? from.search : ''
  const hash = 'hash' in from && typeof from.hash === 'string' ? from.hash : ''
  return sanitizeAuthReturnPath(`${pathname}${search}${hash}`, fallback)
}

export function saveOAuthReturnPath(rawPath: unknown): void {
  const safePath = sanitizeAuthReturnPath(rawPath, '/app')
  try {
    window.sessionStorage.setItem(OAUTH_RETURN_PATH_KEY, safePath)
  } catch {
    // Ignore storage unavailability cleanly.
  }
}

export function peekSavedOAuthReturnPath(fallback = '/app'): string {
  try {
    const saved = window.sessionStorage.getItem(OAUTH_RETURN_PATH_KEY)
    return sanitizeAuthReturnPath(saved, fallback)
  } catch {
    return fallback
  }
}

export function clearSavedOAuthReturnPath(): void {
  try {
    window.sessionStorage.removeItem(OAUTH_RETURN_PATH_KEY)
  } catch {
    // Ignore storage unavailability cleanly.
  }
}
