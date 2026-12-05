import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@supabase/supabase-js'
import { AuthContext, useAuth, type AuthContextValue } from '@/auth/AuthContext'
import { AuthProvider } from '@/auth/AuthProvider'
import { ProtectedRoute } from '@/auth/ProtectedRoute'
import { LoginPage } from '@/pages/LoginPage'

const mocks = vi.hoisted(() => ({
  auth: {
    onAuthStateChange: vi.fn(),
    getSession: vi.fn(),
    signInWithOtp: vi.fn(),
    verifyOtp: vi.fn(),
    updateUser: vi.fn(),
    signOut: vi.fn(),
  },
}))

vi.mock('@/lib/supabase', () => ({ supabase: { auth: mocks.auth } }))

const restoredSession: Session = {
  access_token: 'test-access-token',
  refresh_token: 'test-refresh-token',
  expires_in: 3600,
  expires_at: 1_900_000_000,
  token_type: 'bearer',
  user: {
    id: 'restored-customer',
    app_metadata: {},
    user_metadata: {},
    aud: 'authenticated',
    created_at: '2026-01-01T00:00:00.000Z',
    phone: '+919876543210',
    phone_confirmed_at: '2026-01-01T00:00:00.000Z',
  },
}

function SessionProbe() {
  return (
    <AuthContext.Consumer>
      {(auth) => (
        <p>
          {auth?.loading
            ? 'Restoring session'
            : auth?.session?.user.id ?? 'No session'}
        </p>
      )}
    </AuthContext.Consumer>
  )
}

function AuthActionsProbe() {
  const auth = useAuth()
  return (
    <div>
      <button onClick={() => void auth.requestPhoneOtp('+919876543210', 'sign-in')}>
        Request login OTP
      </button>
      <button
        onClick={() =>
          void auth.requestPhoneOtp('+919876543210', 'sign-up', {
            fullName: 'Asha Rao',
          })
        }
      >
        Request signup OTP
      </button>
      <button onClick={() => void auth.requestPhoneOtp('+919876543210', 'link')}>
        Request link OTP
      </button>
      <button
        onClick={() =>
          void auth.verifyPhoneOtp('+919876543210', '123456', 'link')
        }
      >
        Verify link OTP
      </button>
    </div>
  )
}

function emptyAuthContext(): AuthContextValue {
  return {
    session: null,
    loading: false,
    isConfigured: true,
    initializationError: null,
    requestPhoneOtp: vi.fn(),
    verifyPhoneOtp: vi.fn(),
    signOut: vi.fn(),
  }
}

describe('authentication session and phone OTP access', () => {
  beforeEach(() => {
    mocks.auth.onAuthStateChange.mockReturnValue({
      data: { subscription: { unsubscribe: vi.fn() } },
    })
    mocks.auth.getSession.mockResolvedValue({
      data: { session: restoredSession },
      error: null,
    })
    mocks.auth.signInWithOtp.mockResolvedValue({ error: null })
    mocks.auth.updateUser.mockResolvedValue({ error: null })
    mocks.auth.verifyOtp.mockResolvedValue({
      data: { session: restoredSession },
      error: null,
    })
  })

  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('restores a persisted Supabase session', async () => {
    render(
      <AuthProvider>
        <SessionProbe />
      </AuthProvider>,
    )

    expect(await screen.findByText('restored-customer')).toBeInTheDocument()
    expect(mocks.auth.getSession).toHaveBeenCalledOnce()
  })

  it('redirects an unauthenticated visitor away from a protected route', async () => {
    render(
      <AuthContext.Provider value={emptyAuthContext()}>
        <MemoryRouter initialEntries={['/app']}>
          <Routes>
            <Route
              path="/app"
              element={
                <ProtectedRoute>
                  <p>Private account</p>
                </ProtectedRoute>
              }
            />
            <Route path="/login" element={<p>Phone sign-in page</p>} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>,
    )

    expect(await screen.findByText('Phone sign-in page')).toBeInTheDocument()
    expect(screen.queryByText('Private account')).not.toBeInTheDocument()
  })

  it('signs in existing phone accounts via OTP without overwriting profile metadata', async () => {
    const user = userEvent.setup()
    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthProvider>
          <MemoryRouter>
            <LoginPage />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    )

    expect(screen.getByText('+91')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /email/i })).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/email/i)).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/password/i)).not.toBeInTheDocument()

    fireEvent.change(screen.getByLabelText(/Mobile number/), {
      target: { value: '9876543210' },
    })
    await user.click(screen.getByRole('button', { name: 'Send OTP' }))

    await waitFor(() => {
      expect(mocks.auth.signInWithOtp).toHaveBeenCalledWith({
        phone: '+919876543210',
        options: { shouldCreateUser: false, data: undefined },
      })
    })

    fireEvent.change(screen.getByLabelText('Digit 1 of 6'), {
      target: { value: '123456' },
    })
    await user.click(screen.getByRole('button', { name: 'Verify and continue' }))

    await waitFor(() => {
      expect(mocks.auth.verifyOtp).toHaveBeenCalledWith({
        phone: '+919876543210',
        token: '123456',
        type: 'sms',
      })
    })
  })

  it('uses Supabase OTP modes for login, signup, and verified phone linking', async () => {
    const user = userEvent.setup()
    render(
      <AuthProvider>
        <AuthActionsProbe />
      </AuthProvider>,
    )

    await user.click(screen.getByRole('button', { name: 'Request login OTP' }))
    expect(mocks.auth.signInWithOtp).toHaveBeenCalledWith({
      phone: '+919876543210',
      options: { shouldCreateUser: false, data: undefined },
    })

    await user.click(screen.getByRole('button', { name: 'Request signup OTP' }))
    expect(mocks.auth.signInWithOtp).toHaveBeenLastCalledWith({
      phone: '+919876543210',
      options: {
        shouldCreateUser: true,
        data: {
          full_name: 'Asha Rao',
        },
      },
    })

    await user.click(screen.getByRole('button', { name: 'Request link OTP' }))
    expect(mocks.auth.updateUser).toHaveBeenCalledWith({
      phone: '+919876543210',
    })
    await user.click(screen.getByRole('button', { name: 'Verify link OTP' }))
    expect(mocks.auth.verifyOtp).toHaveBeenCalledWith({
      phone: '+919876543210',
      token: '123456',
      type: 'phone_change',
    })
  })
})
