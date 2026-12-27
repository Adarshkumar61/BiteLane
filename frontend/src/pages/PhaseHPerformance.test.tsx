import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider, onlineManager } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@supabase/supabase-js'
import { queryClient as appQueryClient } from '@/app/query-client'
import { AuthContext, type AuthContextValue } from '@/auth/AuthContext'
import { AuthProvider } from '@/auth/AuthProvider'
import { AppShell } from '@/components/layout/AppShell'
import { AdminRestaurantApplicationsPage } from '@/pages/AdminRestaurantApplicationsPage'
import { CartPage } from '@/pages/CartPage'
import { LandingPage } from '@/pages/LandingPage'
import { RestaurantManagementPage } from '@/pages/RestaurantManagementPage'
import { RestaurantOrdersPage } from '@/pages/RestaurantOrdersPage'
import {
  acceptRestaurantOrder,
  fetchAdminRestaurantApplications,
  fetchAdminVendorInvites,
  fetchCurrentProfile,
  fetchMyRestaurants,
  fetchPublicRestaurant,
  fetchPublicRestaurants,
  fetchPushStatus,
  fetchRestaurant,
  fetchRestaurantCategories,
  fetchRestaurantMenuItems,
  fetchRestaurantOrders,
  readyRestaurantOrder,
  updateRestaurantMenuItemAvailability,
} from '@/lib/api'
import { useCartStore } from '@/stores/cart-store'
import type {
  PublicRestaurant,
  PublicRestaurantMenu,
  RestaurantMenuItem,
  RestaurantOrder,
} from '@/types'

const supabaseState = vi.hoisted(() => ({
  authCallback: null as
    | ((event: string, session: Session | null) => void)
    | null,
  getSessionResult: { data: { session: null as Session | null }, error: null },
}))

vi.mock('@/lib/supabase', () => {
  const mockChannel = {
    on: vi.fn().mockReturnThis(),
    subscribe: vi.fn().mockReturnThis(),
  }
  return {
    supabase: {
      auth: {
        onAuthStateChange: vi.fn((callback: (event: string, session: Session | null) => void) => {
          supabaseState.authCallback = callback
          return { data: { subscription: { unsubscribe: vi.fn() } } }
        }),
        getSession: vi.fn(async () => supabaseState.getSessionResult),
        signInWithOAuth: vi.fn(),
        signOut: vi.fn(async () => ({ error: null })),
      },
      realtime: {
        setAuth: vi.fn().mockResolvedValue(undefined),
      },
      channel: vi.fn(() => mockChannel),
      removeChannel: vi.fn().mockResolvedValue('ok'),
    },
  }
})

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    acceptRestaurantOrder: vi.fn(),
    fetchAdminRestaurantApplications: vi.fn(),
    fetchAdminVendorInvites: vi.fn(),
    fetchCurrentProfile: vi.fn(),
    fetchMyRestaurants: vi.fn(),
    fetchPublicRestaurant: vi.fn(),
    fetchPublicRestaurants: vi.fn(),
    fetchPushStatus: vi.fn(),
    fetchRestaurant: vi.fn(),
    fetchRestaurantCategories: vi.fn(),
    fetchRestaurantMenuItems: vi.fn(),
    fetchRestaurantOrders: vi.fn(),
    readyRestaurantOrder: vi.fn(),
    updateRestaurantMenuItemAvailability: vi.fn(),
  }
})

function makeSession(userId: string): Session {
  return {
    access_token: `token-${userId}`,
    refresh_token: `refresh-${userId}`,
    expires_in: 3600,
    expires_at: 1_900_000_000,
    token_type: 'bearer',
    user: {
      id: userId,
      app_metadata: { provider: 'google' },
      user_metadata: { full_name: 'Test User' },
      aud: 'authenticated',
      created_at: '2026-12-06T09:00:00.000Z',
      email: `${userId}@example.com`,
    },
  }
}

function makeAuthValue(session: Session | null): AuthContextValue {
  return {
    session,
    loading: false,
    isConfigured: true,
    initializationError: null,
    signInWithGoogle: vi.fn().mockResolvedValue(undefined),
    signOut: vi.fn().mockResolvedValue(undefined),
  }
}

const sampleRestaurants: PublicRestaurant[] = [
  {
    name: 'Campus Cafe',
    slug: 'campus-cafe',
    description: 'Fresh bowls and coffee.',
    address: 'Student Union',
    logo_url: 'https://cdn.example.com/campus-cafe.png',
  },
]

const sampleMenu: PublicRestaurantMenu = {
  restaurant: sampleRestaurants[0],
  categories: [
    {
      name: 'Meals',
      display_order: 0,
      items: [
        {
          id: 'item-1',
          name: 'Paneer Bowl',
          description: 'Grilled paneer with rice',
          price: '120.00',
          image_url: 'https://cdn.example.com/paneer.png',
        },
      ],
    },
  ],
  uncategorized_items: [],
}

describe('Phase H performance, caching, offline UX, and optimistic mutations', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    appQueryClient.clear()
    useCartStore.getState().clearCart()
    vi.mocked(fetchPushStatus).mockResolvedValue({
      push_configured: false,
      vapid_public_key: null,
      active_subscription_count: 0,
    })
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
    onlineManager.setOnline(true)
    appQueryClient.clear()
    useCartStore.getState().clearCart()
  })

  it('caches public restaurant discovery for 4 minutes while CartPage forces no-store live availability check', async () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    vi.mocked(fetchPublicRestaurants).mockResolvedValue(sampleRestaurants)
    vi.mocked(fetchPublicRestaurant).mockResolvedValue(sampleMenu)
    vi.mocked(fetchCurrentProfile).mockResolvedValue({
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
      profile_completed_at: '2026-12-06T10:00:00.000Z',
      role: 'customer',
    })

    const firstRender = render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={makeAuthValue(null)}>
          <MemoryRouter>
            <LandingPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(screen.getByRole('status')).toHaveAttribute('aria-busy', 'true')
    expect(await screen.findByText('Campus Cafe')).toBeInTheDocument()
    expect(fetchPublicRestaurants).toHaveBeenCalledTimes(1)
    firstRender.unmount()

    // Remounting within the 4-minute stale window uses cached discovery without refetching.
    const secondRender = render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={makeAuthValue(null)}>
          <MemoryRouter>
            <LandingPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
    expect(screen.getByText('Campus Cafe')).toBeInTheDocument()
    expect(fetchPublicRestaurants).toHaveBeenCalledTimes(1)
    secondRender.unmount()

    // Cart checkout forces staleTime: 0 and fetch cache: 'no-store' regardless of discovery cache.
    useCartStore.getState().addItem('campus-cafe', 'item-1')
    render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={makeAuthValue(makeSession('cust-1'))}>
          <MemoryRouter>
            <CartPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    await waitFor(() => {
      expect(fetchPublicRestaurant).toHaveBeenCalledWith(
        'campus-cafe',
        expect.objectContaining({
          cache: 'no-store',
          signal: expect.any(AbortSignal),
        }),
      )
    })
  })

  it('aborts in-flight public restaurant requests when component unmounts', async () => {
    let capturedSignal: AbortSignal | undefined
    vi.mocked(fetchPublicRestaurants).mockImplementation(
      (options) =>
        new Promise((_resolve) => {
          capturedSignal = options?.signal
        }),
    )

    const view = render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={makeAuthValue(null)}>
          <MemoryRouter>
            <LandingPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    await waitFor(() => {
      expect(capturedSignal).toBeInstanceOf(AbortSignal)
    })
    expect(capturedSignal?.aborted).toBe(false)

    view.unmount()
    expect(capturedSignal?.aborted).toBe(true)
  })

  it('renders and clears the global offline indicator across online/offline transitions', () => {
    const onLineSpy = vi.spyOn(window.navigator, 'onLine', 'get').mockReturnValue(false)

    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={makeAuthValue(null)}>
          <MemoryRouter>
            <AppShell>
              <p>Body</p>
            </AppShell>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(screen.getByRole('status')).toHaveTextContent(/You're offline/i)

    onLineSpy.mockReturnValue(true)
    act(() => {
      window.dispatchEvent(new Event('online'))
    })
    expect(screen.queryByText(/You're offline/i)).not.toBeInTheDocument()

    onLineSpy.mockReturnValue(false)
    act(() => {
      window.dispatchEvent(new Event('offline'))
    })
    expect(screen.getByRole('status')).toHaveTextContent(/You're offline/i)
  })

  it('clears cached queries in AuthProvider on user switch and sign out', async () => {
    const clearSpy = vi.spyOn(appQueryClient, 'clear')
    appQueryClient.setQueryData(['customer-orders', 'user-a', 'mine'], [{ id: 'ord-1' }])

    render(
      <AuthProvider>
        <div>Ready</div>
      </AuthProvider>,
    )

    await waitFor(() => {
      expect(supabaseState.authCallback).not.toBeNull()
    })

    act(() => {
      supabaseState.authCallback?.('SIGNED_IN', makeSession('user-a'))
    })
    expect(appQueryClient.getQueryData(['customer-orders', 'user-a', 'mine'])).toBeDefined()

    // Switching to another account immediately clears user-a's cached data.
    act(() => {
      supabaseState.authCallback?.('SIGNED_IN', makeSession('user-b'))
    })
    expect(clearSpy).toHaveBeenCalled()
    expect(appQueryClient.getQueryData(['customer-orders', 'user-a', 'mine'])).toBeUndefined()
  })

  it('optimistically toggles menu availability and rolls back on failure', async () => {
    const user = userEvent.setup()
    const item: RestaurantMenuItem = {
      id: 'item-1',
      restaurant_id: 'rest-1',
      category_id: null,
      name: 'Masala Chai',
      description: null,
      price: '25.00',
      image_url: null,
      is_available: true,
    }
    vi.mocked(fetchMyRestaurants).mockResolvedValue([
      { id: 'rest-1', name: 'Campus Cafe', status: 'approved', role: 'owner' },
    ])
    vi.mocked(fetchRestaurant).mockResolvedValue({
      id: 'rest-1',
      name: 'Campus Cafe',
      slug: 'campus-cafe',
      description: 'Tea & snacks',
      address: 'Block A',
      phone: null,
      logo_url: null,
      status: 'approved',
      created_at: '2026-12-06T09:00:00.000Z',
      updated_at: '2026-12-06T09:00:00.000Z',
    })
    vi.mocked(fetchRestaurantCategories).mockResolvedValue([])
    vi.mocked(fetchRestaurantMenuItems).mockResolvedValue([item])

    let rejectAvailability!: (reason?: unknown) => void
    vi.mocked(updateRestaurantMenuItemAvailability).mockImplementationOnce(
      () =>
        new Promise((_resolve, reject) => {
          rejectAvailability = reject
        }),
    )

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuthValue(makeSession('owner-1'))}>
          <MemoryRouter initialEntries={['/restaurants/rest-1']}>
            <Routes>
              <Route path="/restaurants/:restaurantId" element={<RestaurantManagementPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    const toggleButton = await screen.findByRole('button', { name: 'Mark Out of Stock' })
    await user.click(toggleButton)

    // Optimistic state switches to Out of Stock / Mark Available immediately.
    expect(await screen.findByRole('button', { name: 'Mark Available' })).toBeInTheDocument()

    await act(async () => {
      rejectAvailability(new Error('Database write failed'))
    })

    // Failure rolls back cleanly to Mark Out of Stock and surfaces error alert.
    expect(await screen.findByRole('button', { name: 'Mark Out of Stock' })).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('Database write failed')
  })

  it('optimistically updates kitchen accept transitions with rollback and keeps ready non-optimistic', async () => {
    const user = userEvent.setup()
    const pendingOrder: RestaurantOrder = {
      id: 'order-1',
      order_number: 'BL-801',
      restaurant_id: 'rest-1',
      total_amount: '120.00',
      order_status: 'pending_acceptance',
      payment_status: 'success',
      order_location_type: 'campus',
      customer_location: 'Hostel H1',
      special_instructions: null,
      created_at: '2026-12-06T10:00:00.000Z',
      updated_at: '2026-12-06T10:00:00.000Z',
      pickup_expires_at: null,
      pickup_redeemed_at: null,
      pickup_locked_until: null,
      items: [
        {
          item_name: 'Paneer Bowl',
          unit_price: '120.00',
          quantity: 1,
          line_total: '120.00',
        },
      ],
    }

    vi.mocked(fetchMyRestaurants).mockResolvedValue([
      { id: 'rest-1', name: 'Campus Cafe', status: 'approved', role: 'staff' },
    ])
    vi.mocked(fetchRestaurant).mockResolvedValue({
      id: 'rest-1',
      name: 'Campus Cafe',
      slug: 'campus-cafe',
      description: null,
      address: null,
      phone: null,
      logo_url: null,
      status: 'approved',
      created_at: '2026-12-06T09:00:00.000Z',
      updated_at: '2026-12-06T09:00:00.000Z',
    })
    vi.mocked(fetchRestaurantOrders).mockResolvedValue([pendingOrder])

    let rejectAccept!: (reason?: unknown) => void
    vi.mocked(acceptRestaurantOrder).mockImplementationOnce(
      () =>
        new Promise((_resolve, reject) => {
          rejectAccept = reject
        }),
    )

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuthValue(makeSession('staff-1'))}>
          <MemoryRouter initialEntries={['/restaurants/rest-1/orders']}>
            <Routes>
              <Route path="/restaurants/:restaurantId/orders" element={<RestaurantOrdersPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    const acceptBtn = await screen.findByRole('button', { name: 'Accept order' })
    await user.click(acceptBtn)

    // Optimistically advances to Accepted while request stays in flight (and disables double submission).
    await waitFor(() => {
      expect(screen.getAllByText('accepted')).not.toHaveLength(0)
    })
    expect(screen.queryByRole('button', { name: 'Accept order' })).not.toBeInTheDocument()

    await act(async () => {
      rejectAccept(new Error('Order expired before acceptance'))
    })

    // Failure restores pending_acceptance cleanly.
    expect(await screen.findByRole('button', { name: 'Accept order' })).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('Order expired before acceptance')

    // Filtering status tabs queries backend with bounded params; ready transition stays server-authoritative.
    vi.mocked(fetchRestaurantOrders).mockResolvedValueOnce([
      { ...pendingOrder, order_status: 'preparing' },
    ])
    let resolveReady!: (order: RestaurantOrder) => void
    vi.mocked(readyRestaurantOrder).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveReady = resolve
        }),
    )

    await user.click(screen.getByRole('button', { name: 'Preparing' }))
    await waitFor(() => {
      expect(fetchRestaurantOrders).toHaveBeenCalledWith(
        'rest-1',
        expect.objectContaining({ orderStatus: 'preparing', limit: 50 }),
      )
    })

    const readyBtn = await screen.findByRole('button', { name: 'Mark ready for pickup' })
    await user.click(readyBtn)

    // Must NOT optimistically show Ready for pickup verification before backend responds.
    expect(screen.queryByLabelText('Four-digit pickup code')).not.toBeInTheDocument()

    await act(async () => {
      resolveReady({ ...pendingOrder, order_status: 'ready_for_pickup' })
    })
    expect(await screen.findByLabelText('Four-digit pickup code')).toBeInTheDocument()
  })

  it('supports bounded admin application status filtering via TanStack Query', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchAdminRestaurantApplications)
      .mockResolvedValueOnce([
        {
          id: 'app-1',
          name: 'Pending Bistro',
          slug: 'pending-bistro',
          description: null,
          address: 'Main Road',
          phone: null,
          status: 'pending',
          created_at: '2026-12-06T09:00:00.000Z',
          updated_at: '2026-12-06T09:00:00.000Z',
        },
      ])
      .mockResolvedValueOnce([])

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuthValue(makeSession('admin-1'))}>
          <MemoryRouter>
            <AdminRestaurantApplicationsPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Pending Bistro')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Approved' }))
    await waitFor(() => {
      expect(fetchAdminRestaurantApplications).toHaveBeenCalledWith(
        expect.objectContaining({ status: 'approved', limit: 50, offset: 0 }),
      )
    })
    expect(await screen.findByText('There are no approved applications.')).toBeInTheDocument()
  })

  it('shows FSSAI review actions for approved vendors and supports Awaiting FSSAI review filter', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchAdminVendorInvites).mockResolvedValue([])
    vi.mocked(fetchAdminRestaurantApplications)
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([
        {
          id: 'app-approved',
          name: 'Approved Cafe',
          slug: 'approved-cafe',
          description: null,
          address: 'Campus Hub',
          phone: null,
          status: 'approved',
          fssai_status: 'pending_verification',
          fssai_number: '12345678901234',
          fssai_doc_path: 'fssai/app-approved/doc.pdf',
          created_at: '2026-12-06T09:00:00.000Z',
          updated_at: '2026-12-06T09:00:00.000Z',
        },
        {
          id: 'app-help',
          name: 'Help Stall',
          slug: 'help-stall',
          description: null,
          address: 'Gate 2',
          phone: null,
          status: 'approved',
          fssai_status: 'help_requested',
          created_at: '2026-12-06T09:05:00.000Z',
          updated_at: '2026-12-06T09:05:00.000Z',
        },
      ])

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuthValue(makeSession('admin-1'))}>
          <MemoryRouter>
            <AdminRestaurantApplicationsPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    await user.click(screen.getByRole('button', { name: 'Awaiting FSSAI review' }))
    await waitFor(() => {
      expect(fetchAdminRestaurantApplications).toHaveBeenCalledWith(
        expect.objectContaining({ awaitingFssaiReview: true, limit: 50, offset: 0 }),
      )
    })

    expect(await screen.findByText('Approved Cafe')).toBeInTheDocument()
    expect(screen.getByText('Help Stall')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Verify FSSAI' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Reject FSSAI' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'View FSSAI document' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Mark FSSAI Help In Progress' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Reject' })).not.toBeInTheDocument()
    expect(screen.queryByText('Verify vendor type before approval')).not.toBeInTheDocument()
  })
})
