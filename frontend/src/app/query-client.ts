import { QueryClient } from '@tanstack/react-query'
import { isNavigatorOnline } from '@/hooks/useOnlineStatus'
import { ApiError } from '@/lib/api'

export const PUBLIC_DISCOVERY_STALE_TIME_MS = 4 * 60 * 1000
export const PUBLIC_DISCOVERY_GC_TIME_MS = 15 * 60 * 1000
export const PROFILE_QUERY_STALE_TIME_MS = 60 * 1000
export const LIVE_ORDER_STALE_TIME_MS = 0

function shouldRetryQuery(failureCount: number, error: unknown): boolean {
  if (!isNavigatorOnline()) {
    return false
  }
  if (error instanceof ApiError && error.status >= 400 && error.status < 500) {
    return false
  }
  // Allow two retries for Render Free cold starts (502/503/network wake-up).
  return failureCount < 2
}

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      networkMode: 'online',
      gcTime: 10 * 60 * 1000,
      retry: shouldRetryQuery,
      retryDelay: (attempt) => Math.min(2000 * 2 ** attempt, 6000),
    },
    mutations: {
      networkMode: 'online',
      retry: false,
    },
  },
})
