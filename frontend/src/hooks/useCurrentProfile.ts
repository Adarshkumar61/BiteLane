import { useQuery } from '@tanstack/react-query'
import { PROFILE_QUERY_STALE_TIME_MS } from '@/app/query-client'
import { useOptionalAuth } from '@/auth/AuthContext'
import { fetchCurrentProfile } from '@/lib/api'

export function useCurrentProfile(options?: { enabled?: boolean }) {
  const auth = useOptionalAuth()
  const session = auth?.session ?? null
  const authLoading = auth?.loading ?? false
  const userId = session?.user.id ?? 'anonymous'
  const enabled = Boolean(
    session?.user.id && !authLoading && (options?.enabled ?? true),
  )

  return useQuery({
    queryKey: ['current-profile', userId],
    queryFn: ({ signal }) => fetchCurrentProfile({ signal }),
    enabled,
    staleTime: PROFILE_QUERY_STALE_TIME_MS,
    refetchOnWindowFocus: false,
    retry: false,
  })
}
