import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@supabase/supabase-js'
import { AuthContext, type AuthContextValue } from '@/auth/AuthContext'
import { ApiError, fetchCurrentProfile, updateCurrentProfile } from '@/lib/api'
import { sanitizeAuthReturnPath } from '@/lib/auth-redirect'
import { AuthCallbackPage } from '@/pages/AuthCallbackPage'
import { CompleteProfilePage } from '@/pages/CompleteProfilePage'
import { LoginPage } from '@/pages/LoginPage'
import { SignupPage } from '@/pages/SignupPage'
import type { Profile } from '@/types'

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    fetchCurrentProfile: vi.fn(),
    updateCurrentProfile: vi.fn(),
  }
})

const googleSession: Session = {
  access_token: 'test-access-token',
  refresh_token: 'test-refresh-token',
  expires_in: 3600,
  expires_at: 1_900_000_000,
  token_type: 'bearer',
  user: {
    id: 'google-user-1',
    app_metadata: { provider: 'google' },
    user_metadata: { full_name: 'Rohan Mehta', name: 'Rohan Mehta' },
    aud: 'authenticated',
    created_at: '2026-12-06T09:00:00.000Z',
    email: 'rohan@example.com',
  },
}

const incompleteProfile: Profile = {
  id: 'google-user-1',
  full_name: 'Rohan Mehta',
  email: 'rohan@example.com',
  phone: null,
  phone_verified: false,
  verified_phone: null,
  phone_verified_at: null,
  default_location_type: null,
  default_location: null,
  profile_completed: false,
  profile_completed_at: null,
  role: 'customer',
}

const completeProfile: Profile = {
  ...incompleteProfile,
  phone: '+919876543210',
  default_location_type: 'campus',
  default_location: 'Hostel 4 Gate',
  profile_completed: true,
  profile_completed_at: '2026-12-06T09:05:00.000Z',
}

function createAuthValue(overrides?: Partial<AuthContextValue>): AuthContextValue {
  return {
    session: null,
    loading: false,
    isConfigured: true,
    initializationError: null,
    signInWithGoogle: vi.fn().mockResolvedValue(undefined),
    signOut: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  }
}

describe('Google-only authentication pages, callback, and profile completion', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    window.history.replaceState({}, '', '/auth/callback')
  })

  afterEach(() => {
    cleanup()
    window.history.replaceState({}, '', '/')
  })

  it('renders identical Google-only entry on /login and /signup with no OTP or password forms', async () => {
    const user = userEvent.setup()
    const authValue = createAuthValue()

    const { unmount } = render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={authValue}>
          <MemoryRouter initialEntries={[{ pathname: '/login', state: { from: { pathname: '/orders' } } }]}>
            <LoginPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(screen.getByRole('button', { name: 'Continue with Google' })).toBeInTheDocument()
    expect(screen.queryByLabelText(/Password/i)).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/Email/i)).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/Mobile number/i)).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Continue with Google' }))
    expect(authValue.signInWithGoogle).toHaveBeenCalledWith('/orders')
    unmount()

    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={authValue}>
          <MemoryRouter initialEntries={['/signup']}>
            <SignupPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
    expect(screen.getByRole('button', { name: 'Continue with Google' })).toBeInTheDocument()
    expect(screen.queryByLabelText(/Password/i)).not.toBeInTheDocument()
  })

  it('shows friendly error if Google signInWithGoogle initiation fails', async () => {
    const user = userEvent.setup()
    const authValue = createAuthValue({
      signInWithGoogle: vi.fn().mockRejectedValue(new Error('Network fetch error')),
    })
    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={authValue}>
          <MemoryRouter initialEntries={['/login']}>
            <LoginPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    await user.click(screen.getByRole('button', { name: 'Continue with Google' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(
      /could not reach google sign-in/i,
    )
  })

  it('handles cancelled OAuth and expired/invalid callbacks safely without blank screens', () => {
    window.history.replaceState({}, '', '/auth/callback?error=access_denied&error_description=User+cancelled')
    const { unmount } = render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={createAuthValue()}>
          <MemoryRouter>
            <AuthCallbackPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
    expect(screen.getByText('Google sign-in cancelled')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Continue with Google' })).toHaveAttribute('href', '/login')
    unmount()

    window.history.replaceState({}, '', '/auth/callback?error=invalid_grant&error_code=bad_oauth_state')
    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={createAuthValue()}>
          <MemoryRouter>
            <AuthCallbackPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
    expect(screen.getByText('Google sign-in problem')).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent(/expired or is invalid/i)
  })

  it('routes first-time Google user to /complete-profile and returning complete user straight to return destination', async () => {
    sessionStorage.setItem('bitelane:oauth-return-path', '/orders')
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce(incompleteProfile)

    const { unmount } = render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={createAuthValue({ session: googleSession })}>
          <MemoryRouter initialEntries={['/auth/callback']}>
            <Routes>
              <Route path="/auth/callback" element={<AuthCallbackPage />} />
              <Route path="/complete-profile" element={<p>Complete profile screen</p>} />
              <Route path="/orders" element={<p>Orders destination</p>} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Complete profile screen')).toBeInTheDocument()
    unmount()

    // Returning customer with completed profile skips /complete-profile and lands on /orders.
    sessionStorage.setItem('bitelane:oauth-return-path', '/orders')
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce(completeProfile)
    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={createAuthValue({ session: googleSession })}>
          <MemoryRouter initialEntries={['/auth/callback']}>
            <Routes>
              <Route path="/auth/callback" element={<AuthCallbackPage />} />
              <Route path="/complete-profile" element={<p>Complete profile screen</p>} />
              <Route path="/orders" element={<p>Orders destination</p>} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Orders destination')).toBeInTheDocument()
    expect(screen.queryByText('Complete profile screen')).not.toBeInTheDocument()
  })

  it('routes restaurant owner/manager/staff to /restaurants and admins to /admin without customer onboarding', async () => {
    // Restaurant operator (has_restaurant_access=true, even without customer default location)
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce({
      ...incompleteProfile,
      has_restaurant_access: true,
    })

    const { unmount } = render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={createAuthValue({ session: googleSession })}>
          <MemoryRouter initialEntries={['/auth/callback']}>
            <Routes>
              <Route path="/auth/callback" element={<AuthCallbackPage />} />
              <Route path="/complete-profile" element={<p>Complete profile screen</p>} />
              <Route path="/restaurants" element={<p>Restaurant dashboard</p>} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Restaurant dashboard')).toBeInTheDocument()
    expect(screen.queryByText('Complete profile screen')).not.toBeInTheDocument()
    unmount()

    // Admin user lands on /admin
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce({
      ...incompleteProfile,
      role: 'admin',
      profile_completed: true,
      has_restaurant_access: false,
    })

    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={createAuthValue({ session: googleSession })}>
          <MemoryRouter initialEntries={['/auth/callback']}>
            <Routes>
              <Route path="/auth/callback" element={<AuthCallbackPage />} />
              <Route path="/complete-profile" element={<p>Complete profile screen</p>} />
              <Route
                path="/admin"
                element={<p>Admin workspace dashboard</p>}
              />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Admin workspace dashboard')).toBeInTheDocument()
    expect(screen.queryByText('Complete profile screen')).not.toBeInTheDocument()
  })

  it('validates Indian mobile and Campus/Outside Campus location on /complete-profile without OTP', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce({
      ...incompleteProfile,
      full_name: null,
    })
    vi.mocked(updateCurrentProfile).mockResolvedValueOnce(completeProfile)

    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={createAuthValue({ session: googleSession })}>
          <MemoryRouter initialEntries={[{ pathname: '/complete-profile', state: { from: { pathname: '/orders' } } }]}>
            <Routes>
              <Route path="/complete-profile" element={<CompleteProfilePage />} />
              <Route path="/orders" element={<p>Orders ready</p>} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    const nameInput = await screen.findByLabelText(/Full name/)
    expect(nameInput).toHaveValue('Rohan Mehta')

    // Invalid Indian number rejected cleanly before submission.
    fireEvent.change(screen.getByLabelText(/Mobile number/), { target: { value: '1234567890' } })
    await user.click(screen.getByRole('radio', { name: 'Campus' }))
    expect(screen.getByText('University Main Gate')).toBeInTheDocument()
    expect(screen.queryByLabelText(/Campus hostel, block/i)).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/Outside-campus street/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/Common campus spots/i)).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Save and continue' }))

    expect(updateCurrentProfile).not.toHaveBeenCalled()
    expect(await screen.findByText(/valid 10-digit Indian mobile number/i)).toBeInTheDocument()

    // Valid Indian mobile submits normalized +91 and University Main Gate without needing any campus address input.
    fireEvent.change(screen.getByLabelText(/Mobile number/), { target: { value: '98765 43210' } })
    await user.click(screen.getByRole('button', { name: 'Save and continue' }))

    await waitFor(() => {
      expect(updateCurrentProfile).toHaveBeenCalledWith({
        full_name: 'Rohan Mehta',
        phone: '+919876543210',
        default_location_type: 'campus',
        default_location: 'University Main Gate',
      })
    })
    expect(await screen.findByText('Orders ready')).toBeInTheDocument()
  })

  it('validates Outside Campus address, trims whitespace, and clears stale state when switching between Campus and Outside Campus', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce({
      ...incompleteProfile,
      full_name: 'Rohan Mehta',
    })
    vi.mocked(updateCurrentProfile).mockResolvedValueOnce({
      ...completeProfile,
      default_location_type: 'outside',
      default_location: 'Opposite East Gate, Main Road',
    })

    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={createAuthValue({ session: googleSession })}>
          <MemoryRouter initialEntries={['/complete-profile']}>
            <Routes>
              <Route path="/complete-profile" element={<CompleteProfilePage />} />
              <Route path="/app" element={<p>App landing</p>} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    fireEvent.change(await screen.findByLabelText(/Mobile number/), { target: { value: '9876543210' } })

    // Select Campus first -> then switch to Outside Campus; address input starts blank and is required.
    await user.click(screen.getByRole('radio', { name: /^Campus/i }))
    await user.click(screen.getByRole('radio', { name: /Outside Campus/i }))

    const outsideTextarea = screen.getByLabelText('Outside-campus street, landmark, or address')
    expect(outsideTextarea).toHaveValue('')
    expect(outsideTextarea).toHaveAttribute('placeholder', 'Write your complete outside-campus address...')

    // Blank/whitespace Outside Campus address cannot submit.
    fireEvent.change(outsideTextarea, { target: { value: '    ' } })
    await user.click(screen.getByRole('button', { name: 'Save and continue' }))
    expect(updateCurrentProfile).not.toHaveBeenCalled()
    expect(
      await screen.findByText('Enter your outside-campus street, landmark, or address.'),
    ).toBeInTheDocument()

    // Switching Outside -> Campus removes textarea, clears validation error, and switching Campus -> Outside shows clean blank input.
    fireEvent.change(outsideTextarea, { target: { value: 'Old Dorm Road 12' } })
    await user.click(screen.getByRole('radio', { name: /^Campus/i }))
    expect(screen.queryByLabelText('Outside-campus street, landmark, or address')).not.toBeInTheDocument()
    expect(
      screen.queryByText('Enter your outside-campus street, landmark, or address.'),
    ).not.toBeInTheDocument()

    await user.click(screen.getByRole('radio', { name: /Outside Campus/i }))
    const freshOutsideTextarea = screen.getByLabelText('Outside-campus street, landmark, or address')
    expect(freshOutsideTextarea).toHaveValue('')

    // Trimmed non-empty Outside Campus address submits cleanly.
    fireEvent.change(freshOutsideTextarea, { target: { value: '  Opposite East Gate, Main Road  ' } })
    await user.click(screen.getByRole('button', { name: 'Save and continue' }))

    await waitFor(() => {
      expect(updateCurrentProfile).toHaveBeenCalledWith({
        full_name: 'Rohan Mehta',
        phone: '+919876543210',
        default_location_type: 'outside',
        default_location: 'Opposite East Gate, Main Road',
      })
    })
  })

  it('submits Campus as University Main Gate after replacing a previously typed Outside Campus address', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce({
      ...incompleteProfile,
      full_name: 'Rohan Mehta',
    })
    vi.mocked(updateCurrentProfile).mockResolvedValueOnce({
      ...completeProfile,
      default_location_type: 'campus',
      default_location: 'University Main Gate',
    })

    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={createAuthValue({ session: googleSession })}>
          <MemoryRouter initialEntries={['/complete-profile']}>
            <Routes>
              <Route path="/complete-profile" element={<CompleteProfilePage />} />
              <Route path="/app" element={<p>App landing</p>} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    fireEvent.change(await screen.findByLabelText(/Mobile number/), { target: { value: '9876543210' } })
    await user.click(screen.getByRole('radio', { name: /Outside Campus/i }))
    fireEvent.change(screen.getByLabelText('Outside-campus street, landmark, or address'), {
      target: { value: 'Temporary Outside Address' },
    })

    await user.click(screen.getByRole('radio', { name: /^Campus/i }))
    await user.click(screen.getByRole('button', { name: 'Save and continue' }))

    await waitFor(() => {
      expect(updateCurrentProfile).toHaveBeenCalledWith({
        full_name: 'Rohan Mehta',
        phone: '+919876543210',
        default_location_type: 'campus',
        default_location: 'University Main Gate',
      })
    })
  })

  it('sanitizes OAuth return paths against open redirects', () => {
    expect(sanitizeAuthReturnPath('https://evil.example/steal')).toBe('/app')
    expect(sanitizeAuthReturnPath('//evil.example/steal')).toBe('/app')
    expect(sanitizeAuthReturnPath('/\\evil.example')).toBe('/app')
    expect(sanitizeAuthReturnPath('/login')).toBe('/app')
    expect(sanitizeAuthReturnPath('/orders/ord-1?view=1')).toBe('/orders/ord-1?view=1')
  })

  it('recovers from temporary callback error on Retry and redirects to /login on Sign out', async () => {
    const user = userEvent.setup()
    const signOutMock = vi.fn().mockResolvedValue(undefined)
    sessionStorage.setItem('bitelane:oauth-return-path', '/orders')

    vi.mocked(fetchCurrentProfile)
      .mockRejectedValueOnce(new ApiError(503, 'Database temporarily unavailable.'))
      .mockResolvedValueOnce(completeProfile)

    const { unmount } = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider
          value={createAuthValue({ session: googleSession, signOut: signOutMock })}
        >
          <MemoryRouter initialEntries={['/auth/callback']}>
            <Routes>
              <Route path="/auth/callback" element={<AuthCallbackPage />} />
              <Route path="/orders" element={<p>Orders destination</p>} />
              <Route path="/login" element={<p>Google login route</p>} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Could not finish signing in')).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent(/database temporarily unavailable/i)
    await user.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('Orders destination')).toBeInTheDocument()
    unmount()

    vi.mocked(fetchCurrentProfile).mockRejectedValueOnce(new Error('Failed to fetch'))
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider
          value={createAuthValue({ session: googleSession, signOut: signOutMock })}
        >
          <MemoryRouter initialEntries={['/auth/callback']}>
            <Routes>
              <Route path="/auth/callback" element={<AuthCallbackPage />} />
              <Route path="/login" element={<p>Google login route</p>} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    await screen.findByText('Could not finish signing in')
    await user.click(screen.getByRole('button', { name: 'Sign out' }))
    await waitFor(() => {
      expect(signOutMock).toHaveBeenCalled()
    })
    expect(await screen.findByText('Google login route')).toBeInTheDocument()
  })

  it('keeps /login usable and keeps Sign in visible in header when an active session cannot verify /auth/me', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchCurrentProfile)
      .mockRejectedValueOnce(new ApiError(503, 'Service temporarily unavailable.'))
      .mockResolvedValueOnce(completeProfile)

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={createAuthValue({ session: googleSession })}>
          <MemoryRouter initialEntries={['/login']}>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route path="/app" element={<p>Account recovery ready</p>} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(
      await screen.findByText(
        /You are signed in with Google, but BiteLane could not verify your profile yet\./i,
      ),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Continue with Google' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Sign in' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Account' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Retry verification' }))
    expect(await screen.findByText('Account recovery ready')).toBeInTheDocument()
  })
})
