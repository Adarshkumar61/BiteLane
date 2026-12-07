import type { Session } from '@supabase/supabase-js'
import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { queryClient } from '@/app/query-client'
import { clearSavedOAuthReturnPath, saveOAuthReturnPath } from '@/lib/auth-redirect'
import { cleanupCurrentDevicePushOnSignOut } from '@/lib/notifications'
import { supabase } from '@/lib/supabase'
import { AuthContext, type AuthContextValue } from './AuthContext'

type AuthState = {
  session: Session | null
  loading: boolean
  initializationError: string | null
}

function getConfiguredClient() {
  if (!supabase) {
    throw new Error(
      'Supabase Auth is not configured. Set VITE_SUPABASE_URL and a publishable key.',
    )
  }
  return supabase
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const authStateRevision = useRef(0)
  const previousUserIdRef = useRef<string | null>(null)
  const [state, setState] = useState<AuthState>({
    session: null,
    loading: Boolean(supabase),
    initializationError: null,
  })

  useEffect(() => {
    if (!supabase) {
      return
    }

    let active = true
    const initialRevision = authStateRevision.current
    const {
      data: { subscription },
    } = supabase.auth.onAuthStateChange((_event, session) => {
      if (active) {
        authStateRevision.current += 1
        const nextUserId = session?.user?.id ?? null
        if (!nextUserId || (previousUserIdRef.current && previousUserIdRef.current !== nextUserId)) {
          queryClient.clear()
        }
        previousUserIdRef.current = nextUserId
        setState({ session, loading: false, initializationError: null })
      }
    })

    void supabase.auth
      .getSession()
      .then(({ data, error }) => {
        if (active && authStateRevision.current === initialRevision) {
          previousUserIdRef.current = error ? null : (data.session?.user?.id ?? null)
          setState({
            session: error ? null : data.session,
            loading: false,
            initializationError: error?.message ?? null,
          })
        }
      })
      .catch((error: unknown) => {
        if (active && authStateRevision.current === initialRevision) {
          previousUserIdRef.current = null
          setState({
            session: null,
            loading: false,
            initializationError:
              error instanceof Error ? error.message : 'Could not restore the session.',
          })
        }
      })

    return () => {
      active = false
      subscription.unsubscribe()
    }
  }, [])

  const value = useMemo<AuthContextValue>(
    () => ({
      ...state,
      isConfigured: Boolean(supabase),
      async signInWithGoogle(returnTo?: string) {
        const client = getConfiguredClient()
        if (returnTo !== undefined) {
          saveOAuthReturnPath(returnTo)
        }
        const redirectTo = `${window.location.origin}/auth/callback`
        const { error } = await client.auth.signInWithOAuth({
          provider: 'google',
          options: {
            redirectTo,
            queryParams: {
              prompt: 'select_account',
            },
          },
        })
        if (error) {
          throw error
        }
      },
      async signOut() {
        await Promise.race([
          cleanupCurrentDevicePushOnSignOut(),
          new Promise<void>((resolve) => {
            window.setTimeout(resolve, 1_500)
          }),
        ])
        const { error } = await getConfiguredClient().auth.signOut({ scope: 'local' })
        if (error) {
          throw error
        }
        authStateRevision.current += 1
        previousUserIdRef.current = null
        clearSavedOAuthReturnPath()
        queryClient.clear()
        setState({
          session: null,
          loading: false,
          initializationError: null,
        })
      },
    }),
    [state],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
