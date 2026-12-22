import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@supabase/supabase-js'
import { AuthContext, type AuthContextValue } from '@/auth/AuthContext'
import { ProtectedRoute } from '@/auth/ProtectedRoute'
import { SiteHeader } from '@/components/layout/SiteHeader'
import { AdminAuditPage } from '@/pages/AdminAuditPage'
import { AdminDashboardPage } from '@/pages/AdminDashboardPage'
import { AdminOrdersPage } from '@/pages/AdminOrdersPage'
import { AdminRefundsPage } from '@/pages/AdminRefundsPage'
import { AdminRestaurantsPage } from '@/pages/AdminRestaurantsPage'
import { LandingPage } from '@/pages/LandingPage'
import { RestaurantDashboardPage } from '@/pages/RestaurantDashboardPage'
import {
  fetchAdminAudit,
  fetchAdminOrders,
  fetchAdminOverview,
  fetchAdminRefundsAndCommissions,
  fetchAdminRestaurants,
  fetchCurrentProfile,
  fetchMyRestaurantSummaries,
  fetchMyRestaurants,
  fetchPublicRestaurants,
  retryAdminRefund,
  suspendAdminRestaurant,
  createAdminManualRefund,
} from '@/lib/api'
import type { Profile } from '@/types'

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    createAdminManualRefund: vi.fn(),
    fetchAdminAudit: vi.fn(),
    fetchAdminOrders: vi.fn(),
    fetchAdminOverview: vi.fn(),
    fetchAdminRefundsAndCommissions: vi.fn(),
    fetchAdminRestaurants: vi.fn(),
    fetchCurrentProfile: vi.fn(),
    fetchMyRestaurantSummaries: vi.fn(),
    fetchMyRestaurants: vi.fn(),
    fetchPublicRestaurants: vi.fn(),
    retryAdminRefund: vi.fn(),
    suspendAdminRestaurant: vi.fn(),
  }
})

function makeSession(id: string): Session {
  return {
    access_token: `token-${id}`,
    refresh_token: `refresh-${id}`,
    expires_in: 3600,
    expires_at: 1_900_000_000,
    token_type: 'bearer',
    user: {
      id,
      // Poison Supabase metadata intentionally to prove client never trusts user metadata for roles.
      app_metadata: { role: 'admin', is_admin: true },
      user_metadata: { role: 'admin', restaurant_owner: true },
      aud: 'authenticated',
      created_at: '2026-12-06T09:00:00.000Z',
      email: `${id}@example.com`,
    },
  }
}

function makeAuth(session: Session | null, loading = false): AuthContextValue {
  return {
    session,
    loading,
    isConfigured: true,
    initializationError: null,
    signInWithGoogle: vi.fn(),
    signOut: vi.fn(),
  }
}

const customerProfile: Profile = {
  id: 'cust-1',
  full_name: 'Asha Rao',
  email: 'cust-1@example.com',
  phone: '+919876543210',
  phone_verified: false,
  verified_phone: null,
  phone_verified_at: null,
  default_location_type: 'campus',
  default_location: 'Main Gate',
  profile_completed: true,
  profile_completed_at: '2026-12-06T09:05:00.000Z',
  has_restaurant_access: false,
  role: 'customer',
}

describe('Phase I role-based navigation, restaurant workspace, and admin dashboard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  afterEach(() => {
    cleanup()
  })

  it('hides privileged nav while role profile loads and isolates nav links strictly by backend role', async () => {
    const user = userEvent.setup()

    // 1. Safe loading state never flashes admin or restaurant navigation.
    let resolveProfile!: (p: Profile) => void
    vi.mocked(fetchCurrentProfile).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveProfile = resolve
        }),
    )

    const { unmount } = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuth(makeSession('cust-1'))}>
          <MemoryRouter initialEntries={['/']}>
            <SiteHeader />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(screen.getByText('Loading navigation…')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Admin dashboard' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Restaurant dashboard' })).not.toBeInTheDocument()

    // Resolving as customer (ignoring poisoned Supabase metadata role='admin') reveals ONLY customer links.
    resolveProfile(customerProfile)
    expect(await screen.findByRole('link', { name: 'Discover restaurants' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'My orders' })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Admin dashboard' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Restaurant dashboard' })).not.toBeInTheDocument()
    unmount()

    // 2. Multi-role customer + restaurant operator gets both customer and restaurant workspace navigation.
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce({
      ...customerProfile,
      id: 'owner-1',
      has_restaurant_access: true,
    })
    vi.mocked(fetchMyRestaurants).mockResolvedValueOnce([
      { id: 'rest-9', name: 'Campus Bowls', status: 'approved', role: 'owner' },
    ])
    vi.mocked(fetchMyRestaurantSummaries).mockResolvedValueOnce([
      {
        id: 'rest-9',
        name: 'Campus Bowls',
        slug: 'campus-bowls',
        status: 'approved',
        role: 'owner',
        pending_acceptance_count: 1,
        accepted_count: 0,
        preparing_count: 0,
        ready_for_pickup_count: 0,
        completed_count: 2,
        total_menu_items: 5,
        available_menu_items: 5,
        today_net_income: '190.00',
        lifetime_net_income: '950.00',
      },
    ])

    const ownerView = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuth(makeSession('owner-1'))}>
          <MemoryRouter initialEntries={['/restaurants']}>
            <SiteHeader />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByRole('link', { name: 'Incoming orders' })).toHaveAttribute(
      'href',
      '/restaurants/rest-9/orders',
    )
    expect(screen.getByRole('link', { name: 'Availability controls' })).toHaveAttribute(
      'href',
      '/restaurants/rest-9#availability',
    )
    expect(screen.queryByRole('link', { name: 'My orders' })).not.toBeInTheDocument()
    expect(screen.queryByLabelText(/Cart,/)).not.toBeInTheDocument()
    expect(await screen.findByText(/Today: ₹190\.00/)).toBeInTheDocument()
    expect(screen.getByText(/Lifetime: ₹950\.00/)).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Admin dashboard' })).not.toBeInTheDocument()
    ownerView.unmount()

    // 3. Admin sees all 7 admin workspace navigation links on desktop & mobile drawer without customer cart.
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce({
      ...customerProfile,
      id: 'admin-1',
      role: 'admin',
      has_restaurant_access: false,
    })

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuth(makeSession('admin-1'))}>
          <MemoryRouter initialEntries={['/admin']}>
            <SiteHeader />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByRole('navigation', { name: 'Admin workspace' })).toBeInTheDocument()
    for (const label of [
      'Admin dashboard',
      'Restaurant applications',
      'Restaurants',
      'Orders and payments',
      'Refunds and settlements',
      'Customers',
      'Audit history',
    ]) {
      expect(screen.getAllByRole('link', { name: label }).length).toBeGreaterThan(0)
    }
    expect(screen.queryByLabelText(/Cart,/)).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /Toggle navigation/i }))
    expect(screen.getByRole('navigation', { name: 'Mobile' })).toBeInTheDocument()
  })

  it('blocks customers without restaurant access from protected restaurant workspace routes', async () => {
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce(customerProfile)

    render(
      <AuthContext.Provider value={makeAuth(makeSession('cust-1'))}>
        <MemoryRouter initialEntries={['/restaurants/rest-9/orders']}>
          <Routes>
            <Route
              path="/restaurants/:restaurantId/orders"
              element={
                <ProtectedRoute allowedRole="customer" requireRestaurantAccess>
                  <p>Secret kitchen orders</p>
                </ProtectedRoute>
              }
            />
            <Route path="/app" element={<p>Account home fallback</p>} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>,
    )

    expect(await screen.findByText('Account home fallback')).toBeInTheDocument()
    expect(screen.queryByText('Secret kitchen orders')).not.toBeInTheDocument()
  })

  it('renders live discovery search without outdated Phase 1 placeholder text', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchPublicRestaurants).mockResolvedValueOnce([
      {
        name: 'Campus Cafe',
        slug: 'campus-cafe',
        description: 'Coffee & snacks',
        address: 'Main Quad',
        logo_url: null,
      },
      {
        name: 'South Mess Express',
        slug: 'south-mess',
        description: 'Dosas',
        address: 'South Hostel',
        logo_url: null,
      },
    ])

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuth(null)}>
          <MemoryRouter>
            <LandingPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Campus Cafe')).toBeInTheDocument()
    expect(screen.getByText('South Mess Express')).toBeInTheDocument()
    expect(screen.queryByText(/Ordering is not available/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/Role dashboards are not shipping/i)).not.toBeInTheDocument()

    await user.type(screen.getByPlaceholderText(/Search kitchens/i), 'Dosa')
    expect(screen.queryByText('Campus Cafe')).not.toBeInTheDocument()
    expect(screen.getByText('South Mess Express')).toBeInTheDocument()
  })

  it('displays real restaurant summary metrics and quick links on RestaurantDashboardPage', async () => {
    vi.mocked(fetchCurrentProfile).mockResolvedValue({
      ...customerProfile,
      id: 'owner-1',
      has_restaurant_access: true,
    })
    vi.mocked(fetchMyRestaurants).mockResolvedValue([
      { id: 'rest-1', name: 'Campus Cafe', status: 'approved', role: 'owner' },
    ])
    vi.mocked(fetchMyRestaurantSummaries).mockResolvedValueOnce([
      {
        id: 'rest-1',
        name: 'Campus Cafe',
        slug: 'campus-cafe',
        status: 'approved',
        role: 'owner',
        pending_acceptance_count: 3,
        accepted_count: 1,
        preparing_count: 2,
        ready_for_pickup_count: 4,
        completed_count: 19,
        available_menu_items: 8,
        total_menu_items: 10,
      },
    ])

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuth(makeSession('owner-1'))}>
          <MemoryRouter initialEntries={['/restaurants']}>
            <RestaurantDashboardPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Campus Cafe')).toBeInTheDocument()
    expect(screen.getByText('8/10')).toBeInTheDocument()
    expect(screen.getByText('19')).toBeInTheDocument()
    const orderLinks = screen.getAllByRole('link', { name: 'Incoming orders' })
    expect(orderLinks.some((el) => el.getAttribute('href') === '/restaurants/rest-1/orders')).toBe(true)
    const availabilityLinks = screen.getAllByRole('link', { name: 'Availability controls' })
    expect(availabilityLinks.some((el) => el.getAttribute('href') === '/restaurants/rest-1#availability')).toBe(true)
  })

  it('renders admin dashboard overview, restaurant suspension, order audit, and honest settlement/audit limits', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchCurrentProfile).mockResolvedValue({
      ...customerProfile,
      id: 'admin-1',
      role: 'admin',
      has_restaurant_access: false,
    })
    vi.mocked(fetchAdminOverview).mockResolvedValueOnce({
      restaurants_by_status: { approved: 5, pending: 2, rejected: 1, suspended: 1 },
      customers: { total: 42, profile_completed: 38, disabled: 1 },
      orders_by_status: {
        pending_acceptance: 2,
        accepted: 1,
        preparing: 1,
        ready_for_pickup: 1,
        completed: 14,
        rejected: 1,
        cancelled: 0,
        expired: 0,
      },
      payments_by_status: { success: 19, reconciliation_required: 1 },
      refunds_by_status: { processed: 1, pending: 1, failed: 0, reconciliation_required: 0 },
      commission_summary: {
        gross_commission: '250.00',
        reversed_commission: '25.00',
        net_commission: '225.00',
      },
      settlement_status: {
        settlement_mode: 'ledger_only',
        razorpay_route_configured: false,
        message: 'Razorpay Route marketplace payouts are not configured yet.',
      },
      audit_capabilities: {
        supported_sources: [
          'AdminAuditLog',
          'OrderStatusHistory',
          'PickupVerificationEvent',
          'RazorpayWebhookEvent',
        ],
        missing_sources: [],
      },
    })

    const overviewRender = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuth(makeSession('admin-1'))}>
          <MemoryRouter initialEntries={['/admin']}>
            <AdminDashboardPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('₹225.00')).toBeInTheDocument()
    expect(screen.getByText(/Razorpay Route marketplace payouts are not configured yet/i)).toBeInTheDocument()
    expect(screen.getByText(/AdminAuditLog/)).toBeInTheDocument()
    overviewRender.unmount()

    // Admin restaurants suspend action.
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    vi.mocked(fetchAdminRestaurants).mockResolvedValue([
      {
        id: 'rest-2',
        name: 'Night Canteen',
        slug: 'night-canteen',
        description: null,
        address: 'Hostel Quad',
        phone: null,
        status: 'approved',
        member_count: 2,
        order_count: 10,
        available_menu_items: 5,
        total_menu_items: 5,
        created_at: '2026-12-01T10:00:00.000Z',
        updated_at: '2026-12-01T10:00:00.000Z',
      },
    ])
    vi.mocked(suspendAdminRestaurant).mockResolvedValueOnce({
      id: 'rest-2',
      name: 'Night Canteen',
      slug: 'night-canteen',
      description: null,
      address: 'Hostel Quad',
      phone: null,
      status: 'suspended',
      member_count: 2,
      order_count: 10,
      available_menu_items: 5,
      total_menu_items: 5,
      created_at: '2026-12-01T10:00:00.000Z',
      updated_at: '2026-12-01T11:00:00.000Z',
    })

    const restaurantsRender = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuth(makeSession('admin-1'))}>
          <MemoryRouter initialEntries={['/admin/restaurants']}>
            <AdminRestaurantsPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    await user.click(await screen.findByRole('button', { name: 'Suspend' }))
    await waitFor(() => {
      expect(suspendAdminRestaurant).toHaveBeenCalledWith('rest-2')
    })
    expect(await screen.findByText(/Night Canteen status updated to suspended/i)).toBeInTheDocument()
    restaurantsRender.unmount()

    // Admin refunds retry, reconciliation indicator, and ineligible reasons.
    vi.mocked(fetchAdminRefundsAndCommissions).mockResolvedValue({
      refunds: [
        {
          id: 'ref-1',
          order_id: 'ord-1',
          order_number: 'BL-401',
          restaurant_name: 'Night Canteen',
          amount: '120.00',
          currency: 'INR',
          status: 'pending',
          source: 'auto_cancel_timeout',
          reason: 'Timed out',
          provider_status: 'pending',
          provider_error_code: null,
          attempt_count: 1,
          retry_eligible: true,
          retry_ineligible_reason: null,
          reconciliation_required: false,
          created_at: '2026-12-06T10:00:00.000Z',
          updated_at: '2026-12-06T10:02:00.000Z',
          processed_at: null,
        },
        {
          id: 'ref-2',
          order_id: 'ord-2',
          order_number: 'BL-402',
          restaurant_name: 'Night Canteen',
          amount: '95.00',
          currency: 'INR',
          status: 'reconciliation_required',
          source: 'admin_manual',
          reason: 'Provider timeout exceeded attempts',
          provider_status: null,
          provider_error_code: 'refund_max_attempts_exceeded',
          attempt_count: 5,
          retry_eligible: false,
          retry_ineligible_reason: 'Refund requires manual reconciliation.',
          reconciliation_required: true,
          created_at: '2026-12-06T09:00:00.000Z',
          updated_at: '2026-12-06T09:30:00.000Z',
          processed_at: null,
        },
      ],
      commissions: [],
      commission_summary: { gross_commission: '0.00', reversed_commission: '0.00', net_commission: '0.00' },
      settlement_status: {
        settlement_mode: 'ledger_only',
        razorpay_route_configured: false,
        message: 'Razorpay Route marketplace payouts are not configured yet.',
      },
    })
    vi.mocked(retryAdminRefund).mockResolvedValueOnce({
      id: 'ref-1',
      order_id: 'ord-1',
      payment_id: 'pay-1',
      amount: '120.00',
      currency: 'INR',
      status: 'processed',
      reason: 'Timed out',
      source: 'auto_cancel_timeout',
      provider_status: 'processed',
      created_at: '2026-12-06T10:00:00.000Z',
      processed_at: '2026-12-06T10:05:00.000Z',
    })

    const refundsRender = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuth(makeSession('admin-1'))}>
          <MemoryRouter initialEntries={['/admin/refunds']}>
            <AdminRefundsPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText(/Retry unavailable: Refund requires manual reconciliation\./i)).toBeInTheDocument()
    const retryButtons = screen.getAllByRole('button', { name: 'Retry refund' })
    expect(retryButtons).toHaveLength(1)
    await user.click(retryButtons[0])
    await waitFor(() => {
      expect(retryAdminRefund).toHaveBeenCalledWith('ref-1')
    })
    refundsRender.unmount()

    // Admin orders enforces server refund eligibility rules cleanly.
    vi.mocked(fetchAdminOrders).mockResolvedValue([
      {
        id: 'ord-elig',
        order_number: 'BL-501',
        restaurant_id: 'rest-2',
        restaurant_name: 'Night Canteen',
        subtotal: '100.00',
        commission_amount: '5.00',
        restaurant_amount: '95.00',
        total_amount: '100.00',
        order_status: 'pending_acceptance',
        payment_status: 'success',
        order_location_type: 'campus',
        reconciliation_reason: null,
        cancellation_reason: null,
        paid_at: '2026-12-06T10:00:00.000Z',
        created_at: '2026-12-06T10:00:00.000Z',
        latest_payment: {
          id: 'pay-501',
          status: 'success',
          amount: '100.00',
          currency: 'INR',
          provider_order_id: 'order_501',
          provider_payment_id: 'pay_501',
        },
        latest_refund: null,
        refund_eligibility: {
          eligible: true,
          action_type: 'initiate',
          reason: null,
        },
      },
      {
        id: 'ord-done',
        order_number: 'BL-502',
        restaurant_id: 'rest-2',
        restaurant_name: 'Night Canteen',
        subtotal: '100.00',
        commission_amount: '5.00',
        restaurant_amount: '95.00',
        total_amount: '100.00',
        order_status: 'completed',
        payment_status: 'success',
        order_location_type: 'campus',
        reconciliation_reason: null,
        cancellation_reason: null,
        paid_at: '2026-12-06T09:00:00.000Z',
        created_at: '2026-12-06T09:00:00.000Z',
        latest_payment: null,
        latest_refund: null,
        refund_eligibility: {
          eligible: false,
          action_type: 'none',
          reason: 'Completed orders are not eligible for manual refund.',
        },
      },
      {
        id: 'ord-retry',
        order_number: 'BL-503',
        restaurant_id: 'rest-2',
        restaurant_name: 'Night Canteen',
        subtotal: '100.00',
        commission_amount: '5.00',
        restaurant_amount: '95.00',
        total_amount: '100.00',
        order_status: 'cancelled',
        payment_status: 'success',
        order_location_type: 'campus',
        reconciliation_reason: null,
        cancellation_reason: 'Timed out',
        paid_at: '2026-12-06T08:00:00.000Z',
        created_at: '2026-12-06T08:00:00.000Z',
        latest_payment: null,
        latest_refund: {
          id: 'ref-503',
          status: 'pending',
          source: 'auto_cancel_timeout',
          amount: '100.00',
          reason: 'Timed out',
          attempt_count: 1,
          provider_error_code: null,
          updated_at: '2026-12-06T08:15:00.000Z',
          processed_at: null,
        },
        refund_eligibility: {
          eligible: true,
          action_type: 'retry',
          reason: null,
        },
      },
    ])
    vi.mocked(createAdminManualRefund).mockResolvedValueOnce({
      id: 'ref-new',
      order_id: 'ord-elig',
      payment_id: 'pay-501',
      amount: '100.00',
      currency: 'INR',
      status: 'processed',
      reason: 'Kitchen closed early',
      source: 'admin_manual',
      provider_status: 'processed',
      created_at: '2026-12-06T10:05:00.000Z',
      processed_at: '2026-12-06T10:05:00.000Z',
    })

    const ordersRender = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuth(makeSession('admin-1'))}>
          <MemoryRouter initialEntries={['/admin/orders']}>
            <AdminOrdersPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
    expect(await screen.findByText('Refund action unavailable: Completed orders are not eligible for manual refund.')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Initiate manual refund' })).toHaveLength(1)
    expect(screen.getAllByRole('button', { name: 'Retry pending refund' })).toHaveLength(1)
    await user.click(screen.getByRole('button', { name: 'Initiate manual refund' }))
    await user.type(screen.getByPlaceholderText(/Manual operator refund/i), 'Kitchen closed early')
    await user.click(screen.getByRole('button', { name: 'Confirm manual refund' }))
    await waitFor(() => {
      expect(createAdminManualRefund).toHaveBeenCalledWith('ord-elig', 'Kitchen closed early')
    })
    ordersRender.unmount()

    vi.mocked(fetchAdminAudit).mockResolvedValueOnce({
      events: [
        {
          id: 'admin-1',
          category: 'admin_action',
          occurred_at: '2026-12-06T10:05:00.000Z',
          event_name: 'refund.initiate',
          subject: 'BL-501',
          detail: 'Admin action refund.initiate (pending_acceptance -> rejected). Reason: Kitchen closed early',
          actor_id: 'admin-1',
          actor_label: 'Admin Ops (admin@example.com)',
          target_type: 'order',
          target_id: 'ord-elig',
          previous_state: 'pending_acceptance',
          new_state: 'rejected',
          reason: 'Kitchen closed early',
        },
        {
          id: 'status-1',
          category: 'order_status',
          occurred_at: '2026-12-06T10:00:00.000Z',
          event_name: 'completed',
          subject: 'BL-401',
          detail: 'Order transitioned ready_for_pickup -> completed',
          actor_id: 'staff-1',
        },
      ],
      total_count: 2,
      has_more: false,
      historical_gap_notice:
        'Admin decisions are persisted in admin_audit_logs from migration 0013_admin_audit_logs onward.',
      supported_sources: ['AdminAuditLog', 'OrderStatusHistory'],
      unsupported_sources: [],
    })

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuth(makeSession('admin-1'))}>
          <MemoryRouter initialEntries={['/admin/audit']}>
            <AdminAuditPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
    expect(await screen.findByText('BL-501 · refund.initiate')).toBeInTheDocument()
    expect(screen.getByText(/Actor: Admin Ops \(admin@example\.com\)/i)).toBeInTheDocument()
    expect(screen.getByText('BL-401 · completed')).toBeInTheDocument()
    expect(screen.getByText(/migration 0013_admin_audit_logs onward/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Admin actions' })).toBeInTheDocument()
  })
})
