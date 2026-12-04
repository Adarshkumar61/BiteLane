import type { Session } from '@supabase/supabase-js'
import { createContext, useContext } from 'react'

export type AuthContextValue = {
  session: Session | null
  loading: boolean
  isConfigured: boolean
  initializationError: string | null
  signIn: (email: string, password: string) => Promise<void>
  requestPhoneOtp: (
    phone: string,
    mode: PhoneAuthMode,
    profile?: PhoneProfileData,
  ) => Promise<void>
  verifyPhoneOtp: (
    phone: string,
    token: string,
    mode: PhoneAuthMode,
  ) => Promise<void>
  signOut: () => Promise<void>
}

export type PhoneAuthMode = 'sign-in' | 'sign-up' | 'link'

export type PhoneProfileData = {
  fullName: string
  email?: string
}

export const AuthContext = createContext<AuthContextValue | null>(null)

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext)
  if (!context) {
    throw new Error('useAuth must be used within AuthProvider')
  }
  return context
}
