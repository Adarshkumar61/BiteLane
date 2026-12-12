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
  fetchMyRestaurants,
  fetchPushStatus,
  updateCurrentProfile,
} from '@/lib/api'
import type { Profile } from '@/types'

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    fetchCurrentProfile: vi.fn(),
    fetchMyRestaurantApplications: vi.fn(),
    fetchMyRestaurants: vi.fn(),
    fetchPushStatus: vi.fn(),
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
    user_metadata: { full_name: 'Asha Rao' },
    aud: 'authenticated',
    created_at: '2026-12-06T09:00:00.000Z',
    email: 'asha@example.com',
  },
}

const completeUnverifiedPhoneProfile: Profile = {
  id: 'google-user-1',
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

function renderAccountPage(session: Session, overrides?: Partial<AuthContextValue>) {
  const value: AuthContextValue = {
    session,
    loading: false,
    isConfigured: true,
    initializationError: null,
    signInWithGoogle: vi.fn().mockResolvedValue(undefined),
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

describe('AccountPage profile and contact management', () => {
  beforeEach(() => {
    vi.mocked(fetchMyRestaurantApplications).mockResolvedValue([])
    vi.mocked(fetchMyRestaurants).mockResolvedValue([])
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

  it('displays manually entered mobile number as unverified with zero OTP prompts', async () => {
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce(completeUnverifiedPhoneProfile)

    renderAccountPage(googleSession)

    expect(await screen.findByText('Signed in as asha@example.com.')).toBeInTheDocument()
    expect(screen.getByText('+919876543210')).toBeInTheDocument()
    expect(screen.getByText(/Unverified contact number/i)).toBeInTheDocument()
    expect(screen.getByText(/Campus · Main Gate/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Send OTP/i })).not.toBeInTheDocument()
  })

  it('allows updating mobile number and Outside Campus location without marking phone verified', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce(completeUnverifiedPhoneProfile)
    vi.mocked(updateCurrentProfile).mockResolvedValueOnce({
      ...completeUnverifiedPhoneProfile,
      phone: '+919123456789',
      default_location_type: 'outside',
      default_location: 'Opposite East Gate',
    })

    renderAccountPage(googleSession)

    await user.click(await screen.findByRole('button', { name: 'Edit profile' }))
    fireEvent.change(screen.getByLabelText(/Mobile number/), {
      target: { value: '9123456789' },
    })
    await user.click(screen.getByRole('radio', { name: 'Outside Campus' }))
    fireEvent.change(screen.getByLabelText(/Outside-campus street/i), {
      target: { value: 'Opposite East Gate' },
    })
    await user.click(screen.getByRole('button', { name: 'Save changes' }))

    await waitFor(() => {
      expect(updateCurrentProfile).toHaveBeenCalledWith({
        full_name: 'Asha Rao',
        phone: '+919123456789',
        default_location_type: 'outside',
        default_location: 'Opposite East Gate',
      })
    })
    expect(await screen.findByText('Your profile details have been updated.')).toBeInTheDocument()
    expect(screen.getByText('+919123456789')).toBeInTheDocument()
    expect(screen.getByText(/Unverified contact number/i)).toBeInTheDocument()
    expect(screen.getByText(/Outside Campus · Opposite East Gate/)).toBeInTheDocument()
  })

  it('hides Open Vendor Dashboard for plain customers and exposes subtle partner onboarding link at bottom', async () => {
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce(completeUnverifiedPhoneProfile)
    vi.mocked(fetchMyRestaurants).mockResolvedValueOnce([])

    renderAccountPage(googleSession)

    expect(await screen.findByText('Signed in as asha@example.com.')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Open Vendor Dashboard' })).not.toBeInTheDocument()
    const partnerLink = screen.getByRole('link', { name: /Partner with us/i })
    expect(partnerLink).toHaveAttribute('href', '/partner/apply')
  })

  it('shows Open Vendor Dashboard when user has an active or pending vendor membership', async () => {
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce(completeUnverifiedPhoneProfile)
    vi.mocked(fetchMyRestaurants).mockResolvedValueOnce([
      {
        id: 'shop-1',
        name: 'Hostel Night Tuck Shop',
        vendor_type: 'shop',
        status: 'pending',
        role: 'owner',
      },
    ])

    renderAccountPage(googleSession)

    const vendorLink = await screen.findByRole('link', { name: 'Open Vendor Dashboard' })
    expect(vendorLink).toHaveAttribute('href', '/restaurants')
  })

  it('switches an existing Outside Campus profile to Campus in edit mode without showing a campus input and preserves sign-out', async () => {
    const user = userEvent.setup()
    const signOutMock = vi.fn().mockResolvedValue(undefined)
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce({
      ...completeUnverifiedPhoneProfile,
      default_location_type: 'outside',
      default_location: 'Opposite East Gate',
    })
    vi.mocked(updateCurrentProfile).mockResolvedValueOnce({
      ...completeUnverifiedPhoneProfile,
      default_location_type: 'campus',
      default_location: 'University Main Gate',
    })

    renderAccountPage(googleSession, { signOut: signOutMock })

    await user.click(await screen.findByRole('button', { name: 'Edit profile' }))
    expect(screen.getByLabelText('Outside-campus street, landmark, or address')).toHaveValue(
      'Opposite East Gate',
    )

    await user.click(screen.getByRole('radio', { name: /^Campus/i }))
    expect(screen.queryByLabelText('Outside-campus street, landmark, or address')).not.toBeInTheDocument()
    expect(screen.getByText('University Main Gate')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Save changes' }))

    await waitFor(() => {
      expect(updateCurrentProfile).toHaveBeenCalledWith({
        full_name: 'Asha Rao',
        phone: '+919876543210',
        default_location_type: 'campus',
        default_location: 'University Main Gate',
      })
    })
    expect(await screen.findByText(/Campus · University Main Gate/)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Sign out' }))
    await waitFor(() => {
      expect(signOutMock).toHaveBeenCalledTimes(1)
    })
  })
})
