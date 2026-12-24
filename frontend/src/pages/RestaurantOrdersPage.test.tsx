import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@supabase/supabase-js'
import { AuthContext, type AuthContextValue } from '@/auth/AuthContext'
import { RestaurantOrdersPage } from '@/pages/RestaurantOrdersPage'
import {
  acceptRestaurantOrder,
  completeRestaurantOrderPickup,
  completeRestaurantOrderWithoutOtp,
  fetchMyRestaurants,
  fetchMyRestaurantSummaries,
  fetchPushStatus,
  fetchRestaurant,
  fetchRestaurantOrders,
  prepareRestaurantOrder,
  readyRestaurantOrder,
  reissueRestaurantOrderPickupCode,
  rejectRestaurantOrder,
  verifyRestaurantOrderPickup,
} from '@/lib/api'
import type {
  RestaurantMemberRole,
  RestaurantMembership,
  RestaurantOrder,
} from '@/types'

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    acceptRestaurantOrder: vi.fn(),
    completeRestaurantOrderPickup: vi.fn(),
    completeRestaurantOrderWithoutOtp: vi.fn(),
    fetchMyRestaurants: vi.fn(),
    fetchMyRestaurantSummaries: vi.fn(),
    fetchPushStatus: vi.fn(),
    fetchRestaurant: vi.fn(),
    fetchRestaurantOrders: vi.fn(),
    prepareRestaurantOrder: vi.fn(),
    readyRestaurantOrder: vi.fn(),
    reissueRestaurantOrderPickupCode: vi.fn(),
    rejectRestaurantOrder: vi.fn(),
    verifyRestaurantOrderPickup: vi.fn(),
  }
})

const staffSession: Session = {
  access_token: 'test-access-token',
  refresh_token: 'test-refresh-token',
  expires_in: 3600,
  expires_at: 1_900_000_000,
  token_type: 'bearer',
  user: {
    id: 'staff-1',
    app_metadata: {},
    user_metadata: { full_name: 'Kitchen Staff' },
    aud: 'authenticated',
    created_at: '2026-01-01T00:00:00.000Z',
  },
}

function makeMembership(
  role: RestaurantMemberRole = 'staff',
  status: RestaurantMembership['status'] = 'approved',
): RestaurantMembership {
  return {
    id: 'rest-1',
    name: 'Campus Cafe',
    status,
    role,
  }
}

function makeRestaurantOrder(
  overrides: Partial<RestaurantOrder> = {},
): RestaurantOrder {
  return {
    id: 'order-1',
    order_number: 'BL-501',
    restaurant_id: 'rest-1',
    total_amount: '160.00',
    order_status: 'pending_acceptance',
    payment_status: 'success',
    order_location_type: 'outside',
    customer_location: 'Opposite East Gate',
    special_instructions: 'Less spicy',
    created_at: '2026-12-05T10:00:00.000Z',
    updated_at: '2026-12-05T10:01:00.000Z',
    pickup_expires_at: null,
    pickup_redeemed_at: null,
    pickup_locked_until: null,
    items: [
      {
        item_name: 'Paneer Wrap',
        unit_price: '80.00',
        quantity: 2,
        line_total: '160.00',
      },
    ],
    ...overrides,
  }
}

function renderRestaurantOrdersPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const authValue: AuthContextValue = {
    session: staffSession,
    loading: false,
    isConfigured: true,
    initializationError: null,
    signInWithGoogle: vi.fn(),
    signOut: vi.fn(),
  }
  return render(
    <QueryClientProvider client={queryClient}>
      <AuthContext.Provider value={authValue}>
        <MemoryRouter initialEntries={['/restaurants/rest-1/orders']}>
          <Routes>
            <Route
              path="/restaurants/:restaurantId/orders"
              element={<RestaurantOrdersPage />}
            />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

describe('RestaurantOrdersPage dashboard and pickup verification', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    window.localStorage.clear()
    vi.mocked(fetchPushStatus).mockResolvedValue({
      push_configured: false,
      vapid_public_key: null,
      active_subscription_count: 0,
    })
    vi.mocked(fetchMyRestaurants).mockResolvedValue([makeMembership('owner')])
    vi.mocked(fetchRestaurant).mockResolvedValue({
      id: 'rest-1',
      name: 'Campus Cafe',
      slug: 'campus-cafe',
      description: null,
      address: 'Student Union',
      phone: null,
      logo_url: null,
      status: 'approved',
      created_at: '2026-12-01T08:00:00.000Z',
      updated_at: '2026-12-01T08:00:00.000Z',
    })
  })

  afterEach(() => {
    cleanup()
  })

  it('shows accessible reduced-motion skeleton loading, retry on error, and empty state when no paid orders are queued', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchRestaurantOrders)
      .mockRejectedValueOnce(new Error('Service temporarily busy'))
      .mockResolvedValueOnce([])

    renderRestaurantOrdersPage()

    const status = await screen.findByRole('status')
    expect(status).toHaveAttribute('aria-busy', 'true')
    expect(status.querySelector('.motion-reduce\\:animate-none')).not.toBeNull()

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Service temporarily busy',
    )
    await user.click(screen.getByRole('button', { name: 'Retry' }))

    expect(
      await screen.findByText(
        'No paid orders are waiting for this restaurant right now.',
      ),
    ).toBeInTheDocument()
  })

  it('displays paid orders, location snapshot, items, never shows phone or Force Complete button across roles', async () => {
    for (const role of ['owner', 'manager', 'staff'] as const) {
      vi.mocked(fetchMyRestaurants).mockResolvedValue([makeMembership(role)])
      vi.mocked(fetchRestaurantOrders).mockResolvedValue([
        makeRestaurantOrder({ order_status: 'ready_for_pickup' }),
      ])

      const { container } = renderRestaurantOrdersPage()

      expect(await screen.findByText('Opposite East Gate')).toBeInTheDocument()
      expect(screen.getAllByText('OUTSIDE').length).toBeGreaterThanOrEqual(1)
      expect(screen.getAllByText(/2 × Paneer Wrap/).length).toBeGreaterThanOrEqual(1)
      expect(container.querySelector('a[href^="tel:"]')).toBeNull()
      expect(screen.queryByRole('button', { name: /force complete/i })).toBeNull()
      expect(
        screen.queryByRole('button', { name: /^complete order$/i }),
      ).toBeNull()
      cleanup()
    }
  })

  it('runs accept -> preparing -> ready -> verify pickup flow cleanly without double submission', async () => {
    const user = userEvent.setup()
    const pendingOrder = makeRestaurantOrder()
    const acceptedOrder = makeRestaurantOrder({ order_status: 'accepted' })
    const preparingOrder = makeRestaurantOrder({ order_status: 'preparing' })
    const readyOrder = makeRestaurantOrder({
      order_status: 'ready_for_pickup',
      pickup_expires_at: '2099-12-06T10:00:00.000Z',
    })
    const completedOrder = makeRestaurantOrder({
      order_status: 'completed',
      pickup_redeemed_at: '2026-12-05T10:20:00.000Z',
    })

    vi.mocked(fetchRestaurantOrders).mockResolvedValue([pendingOrder])
    vi.mocked(acceptRestaurantOrder).mockResolvedValue(acceptedOrder)
    vi.mocked(prepareRestaurantOrder).mockResolvedValue(preparingOrder)
    vi.mocked(readyRestaurantOrder).mockResolvedValue(readyOrder)

    let resolveVerify!: (value: RestaurantOrder) => void
    vi.mocked(verifyRestaurantOrderPickup).mockReturnValue(
      new Promise<RestaurantOrder>((resolve) => {
        resolveVerify = resolve
      }),
    )

    renderRestaurantOrdersPage()

    await user.click(await screen.findByRole('button', { name: 'Accept order' }))
    await user.click(
      await screen.findByRole('button', { name: 'Mark ready for pickup' }),
    )

    expect(
      await screen.findByText(/Ask the customer for their four-digit pickup code/i),
    ).toBeInTheDocument()

    const codeInput = screen.getByLabelText('Four-digit pickup code')
    await user.type(codeInput, '7392')

    const verifyButton = screen.getByRole('button', {
      name: 'Verify & complete pickup',
    })
    await user.click(verifyButton)
    expect(
      screen.getByRole('button', { name: 'Verifying…' }),
    ).toBeDisabled()
    expect(verifyRestaurantOrderPickup).toHaveBeenCalledTimes(1)
    expect(verifyRestaurantOrderPickup).toHaveBeenCalledWith(
      'rest-1',
      'order-1',
      '7392',
    )

    resolveVerify(completedOrder)
    expect(await screen.findByText('Completed')).toBeInTheDocument()
    expect(screen.getByText(/Pickup verified on/)).toBeInTheDocument()
  })

  it('handles reject & refund confirmation workflow', async () => {
    const user = userEvent.setup()
    const pendingOrder = makeRestaurantOrder()
    const rejectedOrder = makeRestaurantOrder({ order_status: 'rejected' })

    vi.mocked(fetchRestaurantOrders).mockResolvedValue([pendingOrder])
    vi.mocked(rejectRestaurantOrder).mockResolvedValue(rejectedOrder)

    renderRestaurantOrdersPage()

    await user.click(
      await screen.findByRole('button', { name: 'Reject & refund' }),
    )
    await user.type(
      screen.getByLabelText('Rejection reason'),
      'Out of paneer stock',
    )
    await user.click(
      screen.getByRole('button', { name: 'Confirm rejection' }),
    )

    await waitFor(() => {
      expect(rejectRestaurantOrder).toHaveBeenCalledWith(
        'rest-1',
        'order-1',
        'Out of paneer stock',
      )
    })
    expect(
      await screen.findByText(
        'No paid orders are waiting for this restaurant right now.',
      ),
    ).toBeInTheDocument()
  })

  it('shows API error on invalid pickup code, disables verification when disabled or expired, and enforces owner/manager-only reissuance', async () => {
    const user = userEvent.setup()
    const readyOrder = makeRestaurantOrder({
      order_status: 'ready_for_pickup',
      pickup_expires_at: '2099-12-06T10:00:00.000Z',
    })

    vi.mocked(fetchRestaurantOrders).mockResolvedValue([readyOrder])
    vi.mocked(verifyRestaurantOrderPickup).mockRejectedValue(
      new Error('Invalid pickup code.'),
    )

    renderRestaurantOrdersPage()

    await user.type(
      await screen.findByLabelText('Four-digit pickup code'),
      '1111',
    )
    await user.click(
      screen.getByRole('button', { name: 'Verify & complete pickup' }),
    )

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Invalid pickup code.',
    )

    cleanup()

    // Disabled code blocks verification and lets owner/manager reissue a replacement code.
    vi.mocked(fetchMyRestaurants).mockResolvedValue([makeMembership('manager')])
    vi.mocked(fetchRestaurantOrders).mockResolvedValue([
      makeRestaurantOrder({
        order_status: 'ready_for_pickup',
        pickup_expires_at: '2099-12-06T10:00:00.000Z',
        pickup_disabled_at: '2026-12-05T10:15:00.000Z',
        pickup_failed_attempts: 5,
      }),
    ])
    vi.mocked(reissueRestaurantOrderPickupCode).mockResolvedValue(
      makeRestaurantOrder({
        order_status: 'ready_for_pickup',
        pickup_expires_at: '2099-12-07T10:15:00.000Z',
        pickup_disabled_at: null,
        pickup_failed_attempts: 0,
        pickup_reissued_at: '2026-12-05T10:20:00.000Z',
        pickup_reissue_count: 1,
      }),
    )
    renderRestaurantOrdersPage()

    expect(await screen.findByRole('alert')).toHaveTextContent(
      /disabled after too many incorrect attempts/i,
    )
    expect(screen.getByLabelText('Four-digit pickup code')).toBeDisabled()
    expect(
      screen.getByRole('button', { name: 'Verify & complete pickup' }),
    ).toBeDisabled()

    await user.click(
      screen.getByRole('button', { name: 'Reissue pickup code' }),
    )
    await waitFor(() => {
      expect(reissueRestaurantOrderPickupCode).toHaveBeenCalledWith(
        'rest-1',
        'order-1',
      )
    })
    expect(
      await screen.findByText(/A replacement pickup code was issued/i),
    ).toBeInTheDocument()
    expect(screen.getByLabelText('Four-digit pickup code')).toBeEnabled()

    cleanup()

    // Staff sees expired/disabled notice but cannot reissue pickup codes.
    vi.mocked(fetchMyRestaurants).mockResolvedValue([makeMembership('staff')])
    vi.mocked(fetchRestaurantOrders).mockResolvedValue([
      makeRestaurantOrder({
        order_status: 'ready_for_pickup',
        pickup_expires_at: '2020-01-01T10:00:00.000Z',
      }),
    ])
    renderRestaurantOrdersPage()

    expect(await screen.findByRole('alert')).toHaveTextContent(
      /This pickup code expired on/,
    )
    expect(screen.getByLabelText('Four-digit pickup code')).toBeDisabled()
    expect(
      screen.queryByRole('button', { name: 'Reissue pickup code' }),
    ).toBeNull()
    expect(
      screen.getByText(
        /Only a restaurant owner or manager can reissue a replacement pickup code/,
      ),
    ).toBeInTheDocument()
  })

  it('disables acceptance once deadline passes and shows non-actionable cancelled banner', async () => {
    vi.mocked(fetchMyRestaurants).mockResolvedValue([makeMembership('owner')])
    vi.mocked(fetchRestaurantOrders).mockResolvedValue([
      makeRestaurantOrder({
        order_status: 'pending_acceptance',
        paid_at: '2020-01-01T10:00:00.000Z',
        acceptance_deadline_at: '2020-01-01T10:05:00.000Z',
      }),
    ])

    renderRestaurantOrdersPage()

    expect(await screen.findByRole('alert')).toHaveTextContent(
      /Acceptance window expired on/,
    )
    expect(
      screen.getByRole('button', { name: 'Accept order' }),
    ).toBeDisabled()
    expect(
      screen.getByRole('button', { name: 'Reject & refund' }),
    ).toBeDisabled()

    cleanup()

    vi.mocked(fetchRestaurantOrders).mockResolvedValue([
      makeRestaurantOrder({
        order_status: 'cancelled',
        cancellation_reason:
          'Order automatically cancelled because the restaurant did not accept within the time limit.',
      }),
    ])

    renderRestaurantOrdersPage()

    expect(await screen.findByText('Cancelled')).toBeInTheDocument()
    expect(
      screen.getByText(/Order automatically cancelled/),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: 'Accept order' }),
    ).toBeNull()
    expect(
      screen.queryByRole('button', { name: 'Verify & complete pickup' }),
    ).toBeNull()
  })

  it('shows accessible repeating alert banner with mute toggle while pending orders remain', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchMyRestaurants).mockResolvedValue([makeMembership('owner')])
    vi.mocked(fetchRestaurantOrders).mockResolvedValue([
      makeRestaurantOrder({ order_status: 'pending_acceptance' }),
    ])

    renderRestaurantOrdersPage()

    expect(
      await screen.findByText('1 paid order waiting for acceptance'),
    ).toBeInTheDocument()

    const muteBtn = screen.getByRole('button', { name: 'Mute sound' })
    await user.click(muteBtn)

    expect(
      screen.getByRole('button', { name: 'Unmute sound' }),
    ).toBeInTheDocument()
    expect(window.localStorage.getItem('bitelane:restaurant-alert-muted')).toBe('true')
  })

  it.each(['owner', 'manager', 'staff'] as const)(
    'supports Complete Without OTP dialog with mandatory non-blank reason for %s role',
    async (role) => {
      const user = userEvent.setup()
      vi.mocked(fetchMyRestaurants).mockResolvedValue([makeMembership(role)])
      vi.mocked(fetchRestaurantOrders).mockResolvedValue([
        makeRestaurantOrder({
          order_status: 'ready_for_pickup',
          pickup_expires_at: '2099-12-06T10:00:00.000Z',
        }),
      ])
      vi.mocked(completeRestaurantOrderWithoutOtp).mockResolvedValueOnce(
        makeRestaurantOrder({
          order_status: 'completed',
          pickup_redeemed_at: null,
          pickup_bypassed_at: '2026-12-18T10:25:00.000Z',
        }),
      )

      renderRestaurantOrdersPage()

      expect(await screen.findByText('Verify Pickup OTP')).toBeInTheDocument()
      await user.click(screen.getByRole('button', { name: 'Complete Without OTP' }))

      const dialog = screen.getByRole('dialog')
      expect(dialog).toBeInTheDocument()

      const confirmBtn = screen.getByRole('button', { name: 'Confirm completion' })
      expect(confirmBtn).toBeDisabled()

      const reasonInput = screen.getByLabelText('Bypass reason')
      await user.type(reasonInput, '   ')
      expect(confirmBtn).toBeDisabled()

      await user.clear(reasonInput)
      await user.type(reasonInput, 'Customer phone battery died at counter')
      expect(confirmBtn).toBeEnabled()

      await user.click(confirmBtn)
      await waitFor(() => {
        expect(completeRestaurantOrderWithoutOtp).toHaveBeenCalledWith(
          'rest-1',
          'order-1',
          'Customer phone battery died at counter',
        )
      })
      expect(await screen.findByText('Completed')).toBeInTheDocument()
      expect(
        screen.getByText(/Completed without OTP \(audit logged\) on/),
      ).toBeInTheDocument()
      expect(
        screen.getByText(/completed without OTP \(audit recorded\)/i),
      ).toBeInTheDocument()
    },
  )

  it('displays error and preserves dialog when Complete Without OTP backend request fails', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchMyRestaurants).mockResolvedValue([makeMembership('staff')])
    vi.mocked(fetchRestaurantOrders).mockResolvedValue([
      makeRestaurantOrder({ order_status: 'ready_for_pickup' }),
    ])
    vi.mocked(completeRestaurantOrderWithoutOtp).mockRejectedValueOnce(
      new Error('Order is not ready for pickup completion.'),
    )

    renderRestaurantOrdersPage()
    await user.click(await screen.findByRole('button', { name: 'Complete Without OTP' }))
    await user.type(
      screen.getByLabelText('Bypass reason'),
      'Verbal confirmation at pickup window',
    )
    await user.click(screen.getByRole('button', { name: 'Confirm completion' }))

    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(screen.getAllByRole('alert').some((el) => el.textContent?.includes('Order is not ready for pickup completion.'))).toBe(true)

    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it.each([
    ['₹0', '0.00'],
    ['₹49', '49.00'],
  ])(
    'shows direct Complete pickup without OTP or bypass controls for %s orders',
    async (_label, amount) => {
      const user = userEvent.setup()
      vi.mocked(fetchMyRestaurants).mockResolvedValue([makeMembership('staff')])
      vi.mocked(fetchRestaurantOrders).mockResolvedValue([
        makeRestaurantOrder({
          total_amount: amount,
          pickup_otp_required: false,
          order_status: 'ready_for_pickup',
          pickup_expires_at: null,
        }),
      ])
      vi.mocked(completeRestaurantOrderPickup).mockResolvedValueOnce(
        makeRestaurantOrder({
          total_amount: amount,
          pickup_otp_required: false,
          order_status: 'completed',
          pickup_redeemed_at: null,
          pickup_bypassed_at: null,
        }),
      )

      renderRestaurantOrdersPage()

      const completeBtn = await screen.findByRole('button', { name: 'Complete pickup' })
      expect(completeBtn).toBeInTheDocument()
      expect(
        screen.getByText(/Orders of ₹49 or below do not require a pickup OTP\./),
      ).toBeInTheDocument()
      expect(screen.queryByText('Verify Pickup OTP')).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Complete Without OTP' })).not.toBeInTheDocument()

      await user.click(completeBtn)

      await waitFor(() => {
        expect(completeRestaurantOrderPickup).toHaveBeenCalledWith('rest-1', 'order-1')
      })
      expect(await screen.findByText('Completed')).toBeInTheDocument()
      expect(
        screen.getByText(/completed without OTP \(₹49 or below\)/i),
      ).toBeInTheDocument()
    },
  )

  it('requires OTP or audited bypass for ₹50 orders', async () => {
    vi.mocked(fetchMyRestaurants).mockResolvedValue([makeMembership('staff')])
    vi.mocked(fetchRestaurantOrders).mockResolvedValue([
      makeRestaurantOrder({
        total_amount: '50.00',
        pickup_otp_required: true,
        order_status: 'ready_for_pickup',
        pickup_expires_at: '2099-12-06T10:00:00.000Z',
      }),
    ])

    renderRestaurantOrdersPage()

    expect(await screen.findByText('Verify Pickup OTP')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Complete Without OTP' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Complete pickup' })).not.toBeInTheDocument()
  })

  it('clears wrong OTP, renders error inline inside Verify Pickup OTP, and avoids full refetch flicker', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchMyRestaurants).mockResolvedValue([makeMembership('owner')])
    vi.mocked(fetchRestaurantOrders).mockResolvedValue([
      makeRestaurantOrder({
        total_amount: '120.00',
        pickup_otp_required: true,
        order_status: 'ready_for_pickup',
        pickup_expires_at: '2099-12-06T10:00:00.000Z',
      }),
    ])
    vi.mocked(verifyRestaurantOrderPickup).mockRejectedValueOnce(
      new Error('Invalid pickup code.'),
    )

    renderRestaurantOrdersPage()

    const otpInput = await screen.findByLabelText('Four-digit pickup code')
    await user.type(otpInput, '9999')
    await user.click(screen.getByRole('button', { name: 'Verify & complete pickup' }))

    expect(await screen.findByText('Invalid pickup code.')).toBeInTheDocument()
    expect(otpInput).toHaveValue('')
    expect(fetchRestaurantOrders).toHaveBeenCalledTimes(1)
  })

  it('shows inline error inside Complete pickup card when low-value completion fails', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchMyRestaurants).mockResolvedValue([makeMembership('staff')])
    vi.mocked(fetchRestaurantOrders).mockResolvedValue([
      makeRestaurantOrder({
        total_amount: '38.00',
        pickup_otp_required: false,
        order_status: 'ready_for_pickup',
        pickup_expires_at: null,
      }),
    ])
    vi.mocked(completeRestaurantOrderPickup).mockRejectedValueOnce(
      new Error('Pickup completion temporarily unavailable.'),
    )

    renderRestaurantOrdersPage()

    await user.click(await screen.findByRole('button', { name: 'Complete pickup' }))
    expect(
      await screen.findByText('Pickup completion temporarily unavailable.'),
    ).toBeInTheDocument()
    expect(fetchRestaurantOrders).toHaveBeenCalledTimes(1)
  })

  it('hides store net income, platform fee, and net payout label for staff when financial fields are null', async () => {
    vi.mocked(fetchMyRestaurants).mockResolvedValue([makeMembership('staff')])
    vi.mocked(fetchMyRestaurantSummaries).mockResolvedValue([
      {
        id: 'rest-1',
        name: 'Campus Kitchen',
        slug: 'campus-kitchen',
        status: 'approved',
        role: 'staff',
        pending_acceptance_count: 1,
        accepted_count: 0,
        preparing_count: 0,
        ready_for_pickup_count: 0,
        completed_count: 0,
        total_menu_items: 10,
        available_menu_items: 8,
        today_net_income: null,
        lifetime_net_income: null,
      },
    ])
    vi.mocked(fetchRestaurantOrders).mockResolvedValue([
      makeRestaurantOrder({
        total_amount: '120.00',
        subtotal: null,
        commission_amount: null,
        restaurant_amount: null,
      }),
    ])

    renderRestaurantOrdersPage()

    expect(await screen.findByRole('heading', { name: 'BL-501' })).toBeInTheDocument()
    expect(screen.queryByText(/Today's net income/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/Lifetime net income/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/BiteLane platform fee/i)).not.toBeInTheDocument()
    expect(screen.queryByText('Your net payout')).not.toBeInTheDocument()
    expect(screen.getByText('Order total')).toBeInTheDocument()
  })
})
