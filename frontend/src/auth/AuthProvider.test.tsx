import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@supabase/supabase-js'
import { AuthContext, useAuth, type AuthContextValue } from '@/auth/AuthContext'
import { AuthProvider } from '@/auth/AuthProvider'
import { ProtectedRoute } from '@/auth/ProtectedRoute'
import { fetchCurrentProfile } from '@/lib/api'
import { peekSavedOAuthReturnPath } from '@/lib/auth-redirect'
import { LoginPage } from '@/pages/LoginPage'
import type { Profile } from '@/types'

const mocks = vi.hoisted(() => ({
  auth: {
    onAuthStateChange: vi.fn(),
    getSession: vi.fn(),
    refreshSession: vi.fn(),
    signInWithOAuth: vi.fn(),
    signOut: vi.fn(),
  },
}))

vi.mock('@/lib/supabase', () => ({ supabase: { auth: mocks.auth } }))
vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    fetchCurrentProfile: vi.fn(),
  }
})

const googleSession: Session = {
  access_token: 'test-access-token',
  refresh_token: 'test-refresh-token',
  expires_in: 3600,
  expires_at: 1_900_000_000,
  token_type: 'bearer',
  user: {
    id: 'google-customer-1',
    app_metadata: { provider: 'google' },
    user_metadata: { full_name: 'Asha Rao', name: 'Asha Rao' },
    aud: 'authenticated',
    created_at: '2026-12-06T09:00:00.000Z',
    email: 'asha@example.com',
  },
}

const completeProfile: Profile = {
  id: 'google-customer-1',
  full_name: 'Asha Rao',
  email: 'asha@example.com',
  phone: '+919876543210',
  phone_verified: false,
  verified_phone: null,
  phone_verified_at: null,
  default_location_type: 'campus',
  default_location: 'Main Gate',
  profile_completed: true,
  profile_completed_at: '2026-12-06T09:05:00.000Z',
  role: 'customer',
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

function SignOutProbe() {
  const { signOut } = useAuth()
  return (
    <button type="button" onClick={() => void signOut()}>
      Trigger sign out
    </button>
  )
}

function emptyAuthContext(): AuthContextValue {
  return {
    session: null,
    loading: false,
    isConfigured: true,
    initializationError: null,
    signInWithGoogle: vi.fn(),
    signOut: vi.fn(),
  }
}

describe('Google-only AuthProvider and ProtectedRoute', () => {
  beforeEach(() => {
    sessionStorage.clear()
    mocks.auth.onAuthStateChange.mockReturnValue({
      data: { subscription: { unsubscribe: vi.fn() } },
    })
    mocks.auth.getSession.mockResolvedValue({
      data: { session: null },
      error: null,
    })
    mocks.auth.refreshSession.mockResolvedValue({
      data: { session: null },
      error: null,
    })
    mocks.auth.signInWithOAuth.mockResolvedValue({ error: null })
    mocks.auth.signOut.mockResolvedValue({ error: null })
  })

  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('restores a persisted Supabase session', async () => {
    mocks.auth.getSession.mockResolvedValueOnce({
      data: { session: googleSession },
      error: null,
    })

    render(
      <AuthProvider>
        <SessionProbe />
      </AuthProvider>,
    )

    expect(await screen.findByText('google-customer-1')).toBeInTheDocument()
    expect(mocks.auth.getSession).toHaveBeenCalledOnce()
  })

  it('redirects an unauthenticated visitor away from a protected route', async () => {
    render(
      <AuthContext.Provider value={emptyAuthContext()}>
        <MemoryRouter initialEntries={['/orders']}>
          <Routes>
            <Route
              path="/orders"
              element={
                <ProtectedRoute allowedRole="customer" requireCompleteProfile>
                  <p>Customer orders</p>
                </ProtectedRoute>
              }
            />
            <Route path="/login" element={<p>Google sign-in page</p>} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>,
    )

    expect(await screen.findByText('Google sign-in page')).toBeInTheDocument()
    expect(screen.queryByText('Customer orders')).not.toBeInTheDocument()
  })

  it('starts Supabase Google OAuth with strict internal return path and without OTP or password fields', async () => {
    const user = userEvent.setup()
    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthProvider>
          <MemoryRouter initialEntries={[{ pathname: '/login', state: { from: { pathname: '/cart' } } }]}>
            <LoginPage />
          </MemoryRouter>
        </AuthProvider>
      </QueryClientProvider>,
    )

    expect(screen.getByRole('button', { name: 'Continue with Google' })).toBeInTheDocument()
    expect(screen.queryByLabelText(/Mobile number/i)).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/Email/i)).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/Password/i)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /OTP/i })).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Continue with Google' }))

    await waitFor(() => {
      expect(mocks.auth.signInWithOAuth).toHaveBeenCalledWith({
        provider: 'google',
        options: {
          redirectTo: `${window.location.origin}/auth/callback`,
          queryParams: { prompt: 'select_account' },
        },
      })
    })
    expect(peekSavedOAuthReturnPath('/app')).toBe('/cart')
  })

  it('redirects incomplete customer profiles to /complete-profile and allows completed profiles through', async () => {
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce({
      ...completeProfile,
      phone: null,
      default_location_type: null,
      default_location: null,
      profile_completed: false,
      profile_completed_at: null,
    })

    const authValue: AuthContextValue = {
      session: googleSession,
      loading: false,
      isConfigured: true,
      initializationError: null,
      signInWithGoogle: vi.fn(),
      signOut: vi.fn(),
    }

    const { unmount } = render(
      <AuthContext.Provider value={authValue}>
        <MemoryRouter initialEntries={['/orders']}>
          <Routes>
            <Route
              path="/orders"
              element={
                <ProtectedRoute allowedRole="customer" requireCompleteProfile>
                  <p>Customer orders</p>
                </ProtectedRoute>
              }
            />
            <Route path="/complete-profile" element={<p>Profile completion step</p>} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>,
    )

    expect(await screen.findByText('Profile completion step')).toBeInTheDocument()
    expect(screen.queryByText('Customer orders')).not.toBeInTheDocument()
    unmount()

    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce(completeProfile)
    render(
      <AuthContext.Provider value={authValue}>
        <MemoryRouter initialEntries={['/orders']}>
          <Routes>
            <Route
              path="/orders"
              element={
                <ProtectedRoute allowedRole="customer" requireCompleteProfile>
                  <p>Customer orders</p>
                </ProtectedRoute>
              }
            />
            <Route path="/complete-profile" element={<p>Profile completion step</p>} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>,
    )

    expect(await screen.findByText('Customer orders')).toBeInTheDocument()
    expect(screen.queryByText('Profile completion step')).not.toBeInTheDocument()
  })

  it('clears saved return path and session on signOut', async () => {
    const user = userEvent.setup()
    mocks.auth.getSession.mockResolvedValueOnce({
      data: { session: googleSession },
      error: null,
    })
    sessionStorage.setItem('bitelane:oauth-return-path', '/orders')

    render(
      <AuthProvider>
        <SignOutProbe />
        <SessionProbe />
      </AuthProvider>,
    )

    await screen.findByText('google-customer-1')
    await user.click(screen.getByRole('button', { name: 'Trigger sign out' }))

    await waitFor(() => {
      expect(mocks.auth.signOut).toHaveBeenCalledWith({ scope: 'local' })
    })
    expect(await screen.findByText('No session')).toBeInTheDocument()
    expect(peekSavedOAuthReturnPath('/app')).toBe('/app')
  })

  it('allows restaurant members and admins onto protected routes without redirecting to customer profile completion, while blocking unauthorized roles and disabled accounts', async () => {
    const authValue: AuthContextValue = {
      session: googleSession,
      loading: false,
      isConfigured: true,
      initializationError: null,
      signInWithGoogle: vi.fn(),
      signOut: vi.fn(),
    }

    // 1. Restaurant staff (role='customer', has_restaurant_access=true, profile_completed=false) accesses /app & /restaurants without customer onboarding trap.
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce({
      ...completeProfile,
      phone: null,
      default_location_type: null,
      default_location: null,
      profile_completed: false,
      profile_completed_at: null,
      has_restaurant_access: true,
    })

    const { unmount } = render(
      <AuthContext.Provider value={authValue}>
        <MemoryRouter initialEntries={['/app']}>
          <Routes>
            <Route
              path="/app"
              element={
                <ProtectedRoute requireCompleteProfile>
                  <p>Account reachable for staff</p>
                </ProtectedRoute>
              }
            />
            <Route path="/complete-profile" element={<p>Profile completion step</p>} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>,
    )
    expect(await screen.findByText('Account reachable for staff')).toBeInTheDocument()
    expect(screen.queryByText('Profile completion step')).not.toBeInTheDocument()
    unmount()

    // 2. Customer manually typing /admin/restaurant-applications is denied and redirected to /app.
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce(completeProfile)
    const { unmount: unmountAdminCheck } = render(
      <AuthContext.Provider value={authValue}>
        <MemoryRouter initialEntries={['/admin/restaurant-applications']}>
          <Routes>
            <Route
              path="/admin/restaurant-applications"
              element={
                <ProtectedRoute allowedRole="admin">
                  <p>Admin console</p>
                </ProtectedRoute>
              }
            />
            <Route path="/app" element={<p>Redirected away from admin</p>} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>,
    )
    expect(await screen.findByText('Redirected away from admin')).toBeInTheDocument()
    expect(screen.queryByText('Admin console')).not.toBeInTheDocument()
    unmountAdminCheck()

    // 3. Suspended/disabled 403 account sees block UI instead of protected content.
    const { ApiError } = await import('@/lib/api')
    vi.mocked(fetchCurrentProfile).mockRejectedValueOnce(
      new ApiError(403, 'User account is disabled or suspended.'),
    )
    render(
      <AuthContext.Provider value={authValue}>
        <MemoryRouter initialEntries={['/app']}>
          <Routes>
            <Route
              path="/app"
              element={
                <ProtectedRoute requireCompleteProfile>
                  <p>Secret home</p>
                </ProtectedRoute>
              }
            />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>,
    )
    expect(await screen.findByRole('alert')).toHaveTextContent(
      /disabled or suspended/i,
    )
    expect(screen.queryByText('Secret home')).not.toBeInTheDocument()
  })

  it('prevents stale getSession from overwriting a newer onAuthStateChange sign-in', async () => {
    const authCallbackRef: {
      current: ((event: string, session: Session | null) => void) | null
    } = { current: null }
    mocks.auth.onAuthStateChange.mockImplementation((cb) => {
      authCallbackRef.current = cb
      return { data: { subscription: { unsubscribe: vi.fn() } } }
    })

    let resolveGetSession!: (result: { data: { session: Session | null }; error: null }) => void
    mocks.auth.getSession.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveGetSession = resolve
        }),
    )

    render(
      <AuthProvider>
        <SessionProbe />
      </AuthProvider>,
    )

    expect(screen.getByText('Restoring session')).toBeInTheDocument()
    authCallbackRef.current?.('SIGNED_IN', googleSession)
    expect(await screen.findByText('google-customer-1')).toBeInTheDocument()

    // Stale getSession resolving with null afterward must NOT clear the active session.
    resolveGetSession({ data: { session: null }, error: null })
    await waitFor(() => {
      expect(screen.getByText('google-customer-1')).toBeInTheDocument()
    })
  })

  it('keeps session on recoverable 503 on /app with Retry and Sign out, and clears invalid session on 401', async () => {
    const user = userEvent.setup()
    const { ApiError } = await import('@/lib/api')
    const signOutMock = vi.fn().mockResolvedValue(undefined)
    const authValue: AuthContextValue = {
      session: googleSession,
      loading: false,
      isConfigured: true,
      initializationError: null,
      signInWithGoogle: vi.fn(),
      signOut: signOutMock,
    }

    vi.mocked(fetchCurrentProfile)
      .mockRejectedValueOnce(new ApiError(503, 'BiteLane is temporarily unavailable.'))
      .mockResolvedValueOnce(completeProfile)

    const { unmount } = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={authValue}>
          <MemoryRouter initialEntries={['/app']}>
            <Routes>
              <Route
                path="/app"
                element={
                  <ProtectedRoute requireCompleteProfile>
                    <p>Verified account home</p>
                  </ProtectedRoute>
                }
              />
              <Route path="/login" element={<p>Login screen</p>} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(
      await screen.findByText('We could not verify your account details. Please try again.'),
    ).toBeInTheDocument()
    expect(signOutMock).not.toHaveBeenCalled()
    expect(screen.queryByRole('link', { name: 'Return to account' })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Back to home' })).toHaveAttribute('href', '/')
    expect(screen.getByRole('button', { name: 'Sign out' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('Verified account home')).toBeInTheDocument()
    unmount()

    // 401 unauthorized clears stale session and navigates cleanly to /login.
    vi.mocked(fetchCurrentProfile).mockRejectedValueOnce(new ApiError(401, 'Expired token'))
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={authValue}>
          <MemoryRouter initialEntries={['/app']}>
            <Routes>
              <Route
                path="/app"
                element={
                  <ProtectedRoute requireCompleteProfile>
                    <p>Verified account home</p>
                  </ProtectedRoute>
                }
              />
              <Route path="/login" element={<p>Login screen</p>} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Login screen')).toBeInTheDocument()
    await waitFor(() => {
      expect(signOutMock).toHaveBeenCalled()
    })
  })
})
