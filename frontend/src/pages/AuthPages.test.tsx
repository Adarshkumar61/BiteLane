import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AuthContext, type AuthContextValue } from '@/auth/AuthContext'
import { LoginPage } from '@/pages/LoginPage'
import { SignupPage } from '@/pages/SignupPage'

function createAuthValue(overrides?: Partial<AuthContextValue>): AuthContextValue {
  return {
    session: null,
    loading: false,
    isConfigured: true,
    initializationError: null,
    signIn: vi.fn().mockResolvedValue(undefined),
    requestPhoneOtp: vi.fn().mockResolvedValue(undefined),
    verifyPhoneOtp: vi.fn().mockResolvedValue(undefined),
    signOut: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  }
}

function renderWithAuth(ui: React.ReactElement, authValue: AuthContextValue) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <AuthContext.Provider value={authValue}>
        <MemoryRouter>{ui}</MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

describe('Phone-first authentication pages', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  afterEach(() => {
    cleanup()
  })

  it('renders phone OTP as the primary sign-in option and toggles email login cleanly', async () => {
    const user = userEvent.setup()
    const authValue = createAuthValue()
    renderWithAuth(<LoginPage />, authValue)

    expect(screen.getByRole('heading', { name: 'Continue with mobile OTP' })).toBeInTheDocument()
    expect(screen.getByText('+91')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Send OTP' })).toBeInTheDocument()
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Continue with email' }))
    expect(screen.getByRole('heading', { name: 'Sign in with email' })).toBeInTheDocument()
    expect(screen.getByLabelText('Email')).toBeInTheDocument()
    expect(screen.getByLabelText('Password')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Use mobile OTP instead' }))
    expect(screen.getByRole('heading', { name: 'Continue with mobile OTP' })).toBeInTheDocument()
  })

  it('prominently renders +91 phone signup immediately and validates full name before requesting OTP', async () => {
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

    expect(screen.getByText('+91')).toBeInTheDocument()
    expect(screen.getByLabelText(/Mobile number/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Send OTP' })).toBeInTheDocument()
    expect(
      screen.getByText(/Sign in using your original phone number or your existing email and password/i),
    ).toBeInTheDocument()
    expect(
      screen.getByText(/creating a second account will not give you access to your existing order history/i),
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
      target: { value: 'Asha Rao' },
    })
    fireEvent.change(screen.getByLabelText(/Email/), {
      target: { value: 'asha@example.test' },
    })
    await user.click(screen.getByRole('button', { name: 'Send OTP' }))

    await waitFor(() => {
      expect(authValue.requestPhoneOtp).toHaveBeenCalledWith(
        '+919876543210',
        'sign-up',
        { fullName: 'Asha Rao', email: 'asha@example.test' },
      )
    })
  })
})
