import type { Session } from '@supabase/supabase-js'
import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { supabase } from '@/lib/supabase'
import {
  AuthContext,
  type AuthContextValue,
  type PhoneAuthMode,
  type PhoneProfileData,
} from './AuthContext'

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
        setState({ session, loading: false, initializationError: null })
      }
    })

    void supabase.auth
      .getSession()
      .then(({ data, error }) => {
        if (active && authStateRevision.current === initialRevision) {
          setState({
            session: error ? null : data.session,
            loading: false,
            initializationError: error?.message ?? null,
          })
        }
      })
      .catch((error: unknown) => {
        if (active && authStateRevision.current === initialRevision) {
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
      async signIn(email, password) {
        const { data, error } = await getConfiguredClient().auth.signInWithPassword({
          email,
          password,
        })
        if (error) {
          throw error
        }
        authStateRevision.current += 1
        setState({
          session: data.session,
          loading: false,
          initializationError: null,
        })
      },
      async requestPhoneOtp(
        phone: string,
        mode: PhoneAuthMode,
        profile?: PhoneProfileData,
      ) {
        const client = getConfiguredClient()
        const { error } =
          mode === 'link'
            ? await client.auth.updateUser({ phone })
            : await client.auth.signInWithOtp({
                phone,
                options: {
                  shouldCreateUser: mode === 'sign-up',
                  data:
                    mode === 'sign-up'
                      ? {
                          full_name: profile?.fullName,
                          profile_email: profile?.email || null,
                        }
                      : undefined,
                },
              })
        if (error) {
          throw error
        }
      },
      async verifyPhoneOtp(phone, token, mode) {
        const { data, error } = await getConfiguredClient().auth.verifyOtp({
          phone,
          token,
          type: mode === 'link' ? 'phone_change' : 'sms',
        })
        if (error) {
          throw error
        }
        if (mode !== 'link' && !data.session) {
          throw new Error('The code was accepted but no sign-in session was returned.')
        }
        authStateRevision.current += 1
        setState((current) => ({
          session: data.session ?? current.session,
          loading: false,
          initializationError: null,
        }))
      },
      async signOut() {
        const { error } = await getConfiguredClient().auth.signOut({ scope: 'local' })
        if (error) {
          throw error
        }
        authStateRevision.current += 1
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
