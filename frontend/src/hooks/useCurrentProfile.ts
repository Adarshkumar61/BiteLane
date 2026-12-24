import { useEffect, useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import { PROFILE_QUERY_STALE_TIME_MS } from '@/app/query-client'
import { useOptionalAuth } from '@/auth/AuthContext'
import { ApiError, fetchCurrentProfile } from '@/lib/api'

function isRevokedAccountError(error: unknown): boolean {
  if (!(error instanceof ApiError)) {
    return false
  }
  if (error.status === 401) {
    return true
  }
  if (error.status === 403) {
    return /not provisioned|disabled|suspended/i.test(error.message)
  }
  return false
}

export function useCurrentProfile(options?: { enabled?: boolean }) {
  const auth = useOptionalAuth()
  const session = auth?.session ?? null
  const authLoading = auth?.loading ?? false
  const signOut = auth?.signOut
  const userId = session?.user.id ?? 'anonymous'
  const enabled = Boolean(
    session?.user.id && !authLoading && (options?.enabled ?? true),
  )
  const signedOutForUserRef = useRef<string | null>(null)

  const query = useQuery({
    queryKey: ['current-profile', userId],
    queryFn: ({ signal }) => fetchCurrentProfile({ signal }),
    enabled,
    staleTime: PROFILE_QUERY_STALE_TIME_MS,
    refetchOnWindowFocus: false,
    retry: false,
  })

  useEffect(() => {
    if (
      enabled &&
      session?.user.id &&
      signOut &&
      query.isError &&
      isRevokedAccountError(query.error) &&
      signedOutForUserRef.current !== session.user.id
    ) {
      signedOutForUserRef.current = session.user.id
      void Promise.resolve(signOut()).catch(() => {})
    }
  }, [enabled, session?.user.id, signOut, query.isError, query.error])

  return query
}
