import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@supabase/supabase-js'
import { AuthContext, type AuthContextValue } from '@/auth/AuthContext'
import { fetchCurrentProfile, fetchMyRestaurantApplications } from '@/lib/api'
import { AccountPage } from '@/pages/AccountPage'
import { LoginPage } from '@/pages/LoginPage'
import { SignupPage } from '@/pages/SignupPage'
import type { Profile } from '@/types'

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    fetchCurrentProfile: vi.fn(),
    fetchMyRestaurantApplications: vi.fn(),
  }
})

function createAuthValue(overrides?: Partial<AuthContextValue>): AuthContextValue {
  return {
    session: null,
    loading: false,
    isConfigured: true,
    initializationError: null,
    requestPhoneOtp: vi.fn().mockResolvedValue(undefined),
    verifyPhoneOtp: vi.fn().mockResolvedValue(undefined),
    signOut: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  }
}

describe('Phone-only authentication pages', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(fetchMyRestaurantApplications).mockResolvedValue([])
  })

  afterEach(() => {
    cleanup()
  })

  it('renders login with Indian mobile OTP only, no name/email fields, and navigates on success', async () => {
    const user = userEvent.setup()
    const authValue = createAuthValue()
    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={authValue}>
          <MemoryRouter initialEntries={[{ pathname: '/login', state: { from: { pathname: '/cart' } } }]}>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route path="/cart" element={<p>Cart destination</p>} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(screen.getByRole('heading', { name: 'Sign in with mobile OTP' })).toBeInTheDocument()
    expect(screen.getByText('+91')).toBeInTheDocument()
    expect(screen.getByLabelText(/Mobile number/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Send OTP' })).toBeInTheDocument()
    expect(screen.queryByLabelText(/Full name/i)).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/Email/i)).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/Password/i)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /email/i })).not.toBeInTheDocument()

    fireEvent.change(screen.getByLabelText(/Mobile number/), {
      target: { value: '9876543210' },
    })
    await user.click(screen.getByRole('button', { name: 'Send OTP' }))

    expect(authValue.requestPhoneOtp).toHaveBeenCalledWith(
      '+919876543210',
      'sign-in',
      undefined,
    )

    fireEvent.change(screen.getByLabelText('Digit 1 of 6'), {
      target: { value: '123456' },
    })
    await user.click(screen.getByRole('button', { name: 'Verify and continue' }))

    await waitFor(() => {
      expect(authValue.verifyPhoneOtp).toHaveBeenCalledWith(
        '+919876543210',
        '123456',
        'sign-in',
      )
    })
    expect(await screen.findByText('Cart destination')).toBeInTheDocument()
  })

  it('requires full name on signup, omits email input, sends full_name metadata, and navigates to /app', async () => {
    const user = userEvent.setup()
    const authValue = createAuthValue()
    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={authValue}>
          <MemoryRouter initialEntries={['/signup']}>
            <Routes>
              <Route path="/signup" element={<SignupPage />} />
              <Route path="/app" element={<p>Account home</p>} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(screen.getByLabelText(/Full name/)).toBeRequired()
    expect(screen.getByText('+91')).toBeInTheDocument()
    expect(screen.getByLabelText(/Mobile number/)).toBeInTheDocument()
    expect(screen.queryByLabelText(/Email/i)).not.toBeInTheDocument()
    expect(
      screen.getByText(/Sign in using your registered mobile number instead of creating another account/i),
    ).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText(/Mobile number/), {
      target: { value: '9876543210' },
    })
    await user.click(screen.getByRole('button', { name: 'Send OTP' }))

    expect(screen.getByRole('alert')).toHaveTextContent(
      'Enter your full name to create your account.',
    )
    expect(authValue.requestPhoneOtp).not.toHaveBeenCalled()

    fireEvent.change(screen.getByLabelText(/Full name/), {
      target: { value: '  Asha Rao  ' },
    })
    await user.click(screen.getByRole('button', { name: 'Send OTP' }))

    await waitFor(() => {
      expect(authValue.requestPhoneOtp).toHaveBeenCalledWith(
        '+919876543210',
        'sign-up',
        { fullName: 'Asha Rao' },
      )
    })

    fireEvent.change(screen.getByLabelText('Digit 1 of 6'), {
      target: { value: '654321' },
    })
    await user.click(screen.getByRole('button', { name: 'Verify and continue' }))

    await waitFor(() => {
      expect(authValue.verifyPhoneOtp).toHaveBeenCalledWith(
        '+919876543210',
        '654321',
        'sign-up',
      )
    })
    expect(await screen.findByText('Account home')).toBeInTheDocument()
  })

  it('retains existing profile data and identity after phone sign-in', async () => {
    const existingSession: Session = {
      access_token: 'test-access-token',
      refresh_token: 'test-refresh-token',
      expires_in: 3600,
      expires_at: 1_900_000_000,
      token_type: 'bearer',
      user: {
        id: 'existing-phone-user',
        app_metadata: {},
        user_metadata: { full_name: 'Rohan Mehta' },
        aud: 'authenticated',
        created_at: '2026-01-01T00:00:00.000Z',
        phone: '+919876543210',
        phone_confirmed_at: '2026-12-01T10:00:00.000Z',
      },
    }
    const existingProfile: Profile = {
      id: 'existing-phone-user',
      full_name: 'Rohan Mehta',
      email: null,
      phone: '+919876543210',
      verified_phone: '+919876543210',
      phone_verified_at: '2026-12-01T10:00:00.000Z',
      role: 'customer',
    }
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce(existingProfile)

    const authValue = createAuthValue({
      session: existingSession,
    })

    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={authValue}>
          <MemoryRouter initialEntries={['/login']}>
            <Routes>
              <Route
                path="/login"
                element={
                  <LoginPage />
                }
              />
              <Route path="/app" element={<AccountPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    fireEvent.change(screen.getByLabelText(/Mobile number/), {
      target: { value: '9876543210' },
    })
    await userEvent.click(screen.getByRole('button', { name: 'Send OTP' }))
    expect(authValue.requestPhoneOtp).toHaveBeenCalledWith('+919876543210', 'sign-in', undefined)

    fireEvent.change(screen.getByLabelText('Digit 1 of 6'), {
      target: { value: '123456' },
    })
    await userEvent.click(screen.getByRole('button', { name: 'Verify and continue' }))

    expect(await screen.findByText('Signed in as +919876543210.')).toBeInTheDocument()
    expect(await screen.findByText('Verified: +919876543210')).toBeInTheDocument()
    await waitFor(() => {
      expect(fetchCurrentProfile).toHaveBeenCalledOnce()
    })
    expect(existingProfile.full_name).toBe('Rohan Mehta')
  })
})
