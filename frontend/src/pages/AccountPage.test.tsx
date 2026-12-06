import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@supabase/supabase-js'
import { AuthContext, type AuthContextValue } from '@/auth/AuthContext'
import { AccountPage } from '@/pages/AccountPage'
import {
  fetchCurrentProfile,
  fetchMyRestaurantApplications,
  fetchPushStatus,
} from '@/lib/api'
import type { Profile } from '@/types'

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    fetchCurrentProfile: vi.fn(),
    fetchMyRestaurantApplications: vi.fn(),
    fetchPushStatus: vi.fn(),
  }
})

const emailSession: Session = {
  access_token: 'test-access-token',
  refresh_token: 'test-refresh-token',
  expires_in: 3600,
  expires_at: 1_900_000_000,
  token_type: 'bearer',
  user: {
    id: 'legacy-user-1',
    app_metadata: {},
    user_metadata: {},
    aud: 'authenticated',
    created_at: '2026-01-01T00:00:00.000Z',
    email: 'legacy@example.test',
  },
}

const phoneOnlySession: Session = {
  ...emailSession,
  user: {
    id: 'phone-user-1',
    app_metadata: {},
    user_metadata: {},
    aud: 'authenticated',
    created_at: '2026-01-01T00:00:00.000Z',
    phone: '+919876543210',
    phone_confirmed_at: '2026-12-01T10:00:00.000Z',
  },
}

const unlinkedProfile: Profile = {
  id: 'legacy-user-1',
  full_name: 'Legacy User',
  email: 'legacy@example.test',
  phone: null,
  verified_phone: null,
  phone_verified_at: null,
  role: 'customer',
}

const linkedProfile: Profile = {
  ...unlinkedProfile,
  phone: '+919876543210',
  verified_phone: '+919876543210',
  phone_verified_at: '2026-12-04T10:00:00.000Z',
}

function renderAccountPage(session: Session, overrides?: Partial<AuthContextValue>) {
  const value: AuthContextValue = {
    session,
    loading: false,
    isConfigured: true,
    initializationError: null,
    requestPhoneOtp: vi.fn().mockResolvedValue(undefined),
    verifyPhoneOtp: vi.fn().mockResolvedValue(undefined),
    signOut: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  }
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <AuthContext.Provider value={value}>
        <MemoryRouter>
          <AccountPage />
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

async function completeLinkOtp() {
  const user = userEvent.setup()
  fireEvent.change(await screen.findByLabelText(/Mobile number/), {
    target: { value: '9876543210' },
  })
  await user.click(screen.getByRole('button', { name: 'Send OTP' }))
  fireEvent.change(screen.getByLabelText('Digit 1 of 6'), {
    target: { value: '123456' },
  })
  await user.click(screen.getByRole('button', { name: 'Verify and continue' }))
}

describe('AccountPage phone verification status', () => {
  beforeEach(() => {
    vi.mocked(fetchMyRestaurantApplications).mockResolvedValue([])
    vi.mocked(fetchPushStatus).mockResolvedValue({
      push_configured: false,
      vapid_public_key: null,
      active_subscription_count: 0,
    })
  })

  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('refreshes /auth/me after phone linking and displays verified status from the backend profile', async () => {
    vi.mocked(fetchCurrentProfile)
      .mockResolvedValueOnce(unlinkedProfile)
      .mockResolvedValueOnce(linkedProfile)

    renderAccountPage(emailSession)

    expect(await screen.findByText('Signed in as legacy@example.test.')).toBeInTheDocument()
    await completeLinkOtp()

    await waitFor(() => {
      expect(fetchCurrentProfile).toHaveBeenCalledTimes(2)
    })
    expect(await screen.findByText('Verified: +919876543210')).toBeInTheDocument()
    expect(
      screen.getByText('Your mobile number has been verified and linked to this account.'),
    ).toBeInTheDocument()
  })

  it('does not claim the phone is linked if refreshing the backend profile fails', async () => {
    vi.mocked(fetchCurrentProfile)
      .mockResolvedValueOnce(unlinkedProfile)
      .mockRejectedValueOnce(new Error('Could not load profile'))

    renderAccountPage(emailSession)

    await completeLinkOtp()

    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load profile')
    expect(screen.queryByText(/Verified:/)).not.toBeInTheDocument()
    expect(
      screen.queryByText('Your mobile number has been verified and linked to this account.'),
    ).not.toBeInTheDocument()
  })

  it('does not claim the phone is linked if the refreshed backend profile is still unverified', async () => {
    vi.mocked(fetchCurrentProfile)
      .mockResolvedValueOnce(unlinkedProfile)
      .mockResolvedValueOnce(unlinkedProfile)

    renderAccountPage(emailSession)

    await completeLinkOtp()

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'your profile does not confirm a verified mobile number yet',
    )
    expect(screen.queryByText(/Verified:/)).not.toBeInTheDocument()
  })

  it('shows the verified mobile number as the account identifier for phone-only users', async () => {
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce({
      id: 'phone-user-1',
      full_name: 'Phone User',
      email: null,
      phone: '+919876543210',
      verified_phone: '+919876543210',
      phone_verified_at: '2026-12-01T10:00:00.000Z',
      role: 'customer',
    })

    renderAccountPage(phoneOnlySession)

    expect(await screen.findByText('Signed in as +919876543210.')).toBeInTheDocument()
    expect(screen.getByText('Verified: +919876543210')).toBeInTheDocument()
  })

  it('confirms phone linking from /auth/me even when refreshing restaurant applications fails', async () => {
    vi.mocked(fetchCurrentProfile)
      .mockResolvedValueOnce(unlinkedProfile)
      .mockResolvedValueOnce(linkedProfile)
    vi.mocked(fetchMyRestaurantApplications)
      .mockResolvedValueOnce([])
      .mockRejectedValueOnce(new Error('Applications service unavailable'))

    renderAccountPage(emailSession)

    await completeLinkOtp()

    expect(await screen.findByText('Verified: +919876543210')).toBeInTheDocument()
    expect(
      screen.getByText('Your mobile number has been verified and linked to this account.'),
    ).toBeInTheDocument()
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Applications service unavailable')
    expect(alert).not.toHaveTextContent('mobile number')
  })

  it('scopes phone-link refresh state to the active account across account switches', async () => {
    let resolveAccountARefresh!: (profile: Profile) => void
    const accountARefreshPromise = new Promise<Profile>((resolve) => {
      resolveAccountARefresh = resolve
    })

    const accountBSession: Session = {
      ...emailSession,
      user: {
        ...emailSession.user,
        id: 'legacy-user-2',
        email: 'second@example.test',
      },
    }
    const accountBProfile: Profile = {
      id: 'legacy-user-2',
      full_name: 'Second User',
      email: 'second@example.test',
      phone: null,
      verified_phone: null,
      phone_verified_at: null,
      role: 'customer',
    }

    vi.mocked(fetchCurrentProfile)
      .mockResolvedValueOnce(unlinkedProfile)
      .mockReturnValueOnce(accountARefreshPromise)
      .mockResolvedValueOnce(accountBProfile)

    const authValue = (session: Session): AuthContextValue => ({
      session,
      loading: false,
      isConfigured: true,
      initializationError: null,
      requestPhoneOtp: vi.fn().mockResolvedValue(undefined),
      verifyPhoneOtp: vi.fn().mockResolvedValue(undefined),
      signOut: vi.fn().mockResolvedValue(undefined),
    })

    const queryClient = new QueryClient()
    const { rerender } = render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={authValue(emailSession)}>
          <MemoryRouter>
            <AccountPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    await completeLinkOtp()
    expect(await screen.findByText('Confirming linked mobile number…')).toBeInTheDocument()

    rerender(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={authValue(accountBSession)}>
          <MemoryRouter>
            <AccountPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Signed in as second@example.test.')).toBeInTheDocument()
    expect(screen.queryByText('Confirming linked mobile number…')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Send OTP' })).toBeInTheDocument()

    resolveAccountARefresh(linkedProfile)
    await waitFor(() => {
      expect(screen.getByText('Signed in as second@example.test.')).toBeInTheDocument()
    })
    expect(screen.queryByText('Confirming linked mobile number…')).not.toBeInTheDocument()
    expect(screen.queryByText(/Verified:/)).not.toBeInTheDocument()
    fireEvent.change(screen.getByLabelText(/Mobile number/), {
      target: { value: '9123456789' },
    })
    expect(screen.getByRole('button', { name: 'Send OTP' })).toBeEnabled()
  })
})
