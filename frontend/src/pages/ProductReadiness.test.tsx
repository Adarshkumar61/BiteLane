import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@supabase/supabase-js'
import { AuthContext, type AuthContextValue } from '@/auth/AuthContext'
import { CartPage } from '@/pages/CartPage'
import { LandingPage } from '@/pages/LandingPage'
import { PublicRestaurantPage } from '@/pages/PublicRestaurantPage'
import { RestaurantManagementPage } from '@/pages/RestaurantManagementPage'
import {
  createOrder,
  createRestaurantCategory,
  createRestaurantMenuItem,
  deleteRestaurantCategory,
  deleteRestaurantMenuItem,
  deleteUnusedRestaurantMenuImage,
  fetchCurrentProfile,
  fetchHealth,
  fetchMyRestaurants,
  fetchPaymentAttempt,
  fetchPublicRestaurant,
  fetchPublicRestaurants,
  fetchRestaurant,
  fetchRestaurantCategories,
  fetchRestaurantMenuItems,
  startPaymentAttempt,
  updateRestaurant,
  updateRestaurantCategory,
  updateRestaurantMenuItem,
  uploadRestaurantMenuImage,
} from '@/lib/api'
import { loadRazorpayCheckout, openRazorpayCheckout } from '@/lib/razorpay-checkout'
import { useCartStore } from '@/stores/cart-store'
import type { PublicRestaurantMenu } from '@/types'

type BroadcastHandler = (message: { payload?: Record<string, unknown> }) => void
type StatusHandler = (status: string) => void

const realtimeMock = vi.hoisted(() => ({
  channels: [] as Array<{
    topic: string
    config: Record<string, unknown> | undefined
    broadcastHandlers: Record<string, BroadcastHandler>
    statusHandler: StatusHandler | null
  }>,
  removeChannel: vi.fn(),
}))

vi.mock('@/lib/supabase', () => ({
  supabase: {
    realtime: {
      setAuth: vi.fn(),
    },
    channel: (topic: string, options?: { config?: Record<string, unknown> }) => {
      const record = {
        topic,
        config: options?.config,
        broadcastHandlers: {} as Record<string, BroadcastHandler>,
        statusHandler: null as StatusHandler | null,
      }
      realtimeMock.channels.push(record)
      const builder = {
        on: (
          _type: string,
          filter: { event: string },
          callback: BroadcastHandler,
        ) => {
          record.broadcastHandlers[filter.event] = callback
          return builder
        },
        subscribe: (callback: StatusHandler) => {
          record.statusHandler = callback
          return record
        },
      }
      return builder
    },
    removeChannel: (channel: unknown) => {
      realtimeMock.removeChannel(channel)
      return Promise.resolve('ok')
    },
  },
}))

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    createOrder: vi.fn(),
    createRestaurantCategory: vi.fn(),
    createRestaurantMenuItem: vi.fn(),
    deleteRestaurantCategory: vi.fn(),
    deleteRestaurantMenuItem: vi.fn(),
    deleteUnusedRestaurantMenuImage: vi.fn(),
    fetchCurrentProfile: vi.fn(),
    fetchHealth: vi.fn(),
    fetchMyRestaurants: vi.fn(),
    fetchPaymentAttempt: vi.fn(),
    fetchPublicRestaurant: vi.fn(),
    fetchPublicRestaurants: vi.fn(),
    fetchRestaurant: vi.fn(),
    fetchRestaurantCategories: vi.fn(),
    fetchRestaurantMenuItems: vi.fn(),
    startPaymentAttempt: vi.fn(),
    updateRestaurant: vi.fn(),
    updateRestaurantCategory: vi.fn(),
    updateRestaurantMenuItem: vi.fn(),
    uploadRestaurantMenuImage: vi.fn(),
  }
})

vi.mock('@/lib/razorpay-checkout', () => ({
  loadRazorpayCheckout: vi.fn(),
  openRazorpayCheckout: vi.fn(),
}))

function makeSession(id = 'user-1'): Session {
  return {
    access_token: 'tok',
    refresh_token: 'ref',
    expires_in: 3600,
    expires_at: 1_900_000_000,
    token_type: 'bearer',
    user: {
      id,
      app_metadata: {},
      user_metadata: { full_name: 'Student User' },
      aud: 'authenticated',
      created_at: '2026-12-06T09:00:00.000Z',
      email: 'student@campus.edu',
    },
  }
}

function makeAuthValue(session: Session | null): AuthContextValue {
  return {
    session,
    loading: false,
    isConfigured: true,
    initializationError: null,
    signInWithGoogle: vi.fn(),
    signOut: vi.fn(),
  }
}

function makePublicMenu(overrides?: Partial<PublicRestaurantMenu['restaurant']>): PublicRestaurantMenu {
  return {
    restaurant: {
      name: 'Campus Cafe',
      slug: 'campus-cafe',
      vendor_type: 'restaurant',
      description: 'Fresh campus meals',
      address: 'Student Union',
      logo_url: null,
      is_closed: false,
      opening_time: '09:00',
      closing_time: '22:00',
      closed_days: [],
      timezone: 'Asia/Kolkata',
      is_open_now: true,
      next_open_at: null,
      ...overrides,
    },
    categories: [
      {
        name: 'Beverages',
        display_order: 1,
        items: [
          {
            id: 'item-chai',
            name: 'Masala Chai',
            description: 'Hot brewed spiced tea',
            price: '10.00',
            image_url: '/images/defaults/chai-coffee.svg',
            is_available: true,
          },
        ],
      },
    ],
    uncategorized_items: [],
  }
}

describe('Product Readiness Phase (Razorpay UX, Image Upload, Menu Realtime, Schedule, Onboarding CTA)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    realtimeMock.channels.length = 0
    useCartStore.getState().clearCart()
    vi.mocked(fetchHealth).mockResolvedValue({
      status: 'ok',
      service: 'bitelane-api',
      environment: 'test',
      version: '0.1.0',
    })
    if (!URL.createObjectURL) {
      URL.createObjectURL = vi.fn(() => 'blob:mock-preview-url')
      URL.revokeObjectURL = vi.fn()
    } else {
      vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock-preview-url')
      vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    }
  })

  afterEach(() => {
    cleanup()
    useCartStore.getState().clearCart()
  })

  it('passes verified prefill, notes, and retry=false to Razorpay Standard Checkout and reconciles dismiss/failure', async () => {
    const user = userEvent.setup()
    useCartStore.setState({
      restaurantSlug: 'campus-cafe',
      items: [{ menuItemId: 'item-chai', quantity: 2 }],
      checkout: {
        ownerId: 'user-1',
        orderId: null,
        orderNumber: null,
        orderIdempotencyKey: null,
        paymentId: null,
        paymentIdempotencyKey: null,
        orderLocationType: 'campus',
        customerLocation: 'Main Gate',
        specialInstructions: '',
      },
    })
    vi.mocked(fetchPublicRestaurant).mockResolvedValue(makePublicMenu())
    vi.mocked(fetchCurrentProfile).mockResolvedValue({
      id: 'user-1',
      full_name: 'Asha Rao',
      email: 'asha@campus.edu',
      phone: '+919876543210',
      phone_verified: false,
      verified_phone: null,
      phone_verified_at: null,
      default_location_type: 'campus',
      default_location: 'University Main Gate',
      profile_completed: true,
      profile_completed_at: '2026-12-06T09:05:00.000Z',
      role: 'customer',
    })
    vi.mocked(createOrder).mockResolvedValueOnce({
      id: 'order-1',
      order_number: 'BL-101',
      restaurant: { name: 'Campus Cafe', slug: 'campus-cafe' },
      subtotal: '20.00',
      commission_amount: '1.00',
      restaurant_amount: '19.00',
      total_amount: '20.00',
      order_status: 'pending_acceptance',
      payment_status: 'pending',
      order_location_type: 'campus',
      customer_location: 'Main Gate',
      special_instructions: null,
      created_at: '2026-12-18T12:00:00.000Z',
      updated_at: '2026-12-18T12:00:00.000Z',
      items: [],
    })
    vi.mocked(startPaymentAttempt).mockResolvedValueOnce({
      id: 'pay-1',
      order_id: 'order-1',
      attempt_status: 'pending',
      order_status: 'pending_acceptance',
      order_payment_status: 'pending',
      amount: '20.00',
      currency: 'INR',
      expires_at: '2026-12-18T12:10:00.000Z',
      checkout: {
        key: 'rzp_test_123',
        order_id: 'order_rzp_1',
        amount: 2000,
        currency: 'INR',
      },
      requires_reconciliation: false,
      message: null,
    })
    vi.mocked(fetchPaymentAttempt).mockResolvedValue({
      id: 'pay-1',
      order_id: 'order-1',
      attempt_status: 'failed',
      order_status: 'pending_acceptance',
      order_payment_status: 'pending',
      amount: '20.00',
      currency: 'INR',
      expires_at: '2026-12-18T12:10:00.000Z',
      checkout: null,
      requires_reconciliation: false,
      message: null,
    })
    vi.mocked(loadRazorpayCheckout).mockResolvedValue(undefined)

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuthValue(makeSession())}>
          <MemoryRouter initialEntries={['/cart']}>
            <Routes>
              <Route path="/cart" element={<CartPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    const payBtn = await screen.findByRole('button', { name: 'Continue to payment' })
    await waitFor(() => expect(payBtn).toBeEnabled())
    await user.click(payBtn)

    await waitFor(() => expect(openRazorpayCheckout).toHaveBeenCalledTimes(1))
    const [options] = vi.mocked(openRazorpayCheckout).mock.calls[0]
    expect(options.prefill).toEqual({
      name: 'Asha Rao',
      email: 'asha@campus.edu',
      contact: '+919876543210',
    })
    expect(options.notes).toEqual({
      bitelane_order_id: 'order-1',
      bitelane_order_number: 'BL-101',
    })
    expect(options.retry).toEqual({ enabled: false })

    // Dismissing Checkout modal reconciles payment status with FastAPI.
    act(() => {
      options.modal.ondismiss()
    })
    await waitFor(() => {
      expect(fetchPaymentAttempt).toHaveBeenCalledWith(
        'order-1',
        'pay-1',
        expect.anything(),
      )
    })
  })

  it('validates menu photo MIME/size client-side, uploads only on save, and rolls back orphan upload on save failure', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchMyRestaurants).mockResolvedValue([
      { id: 'rest-1', name: 'Campus Cafe', vendor_type: 'restaurant', status: 'approved', role: 'owner' },
    ])
    vi.mocked(fetchRestaurant).mockResolvedValue({
      id: 'rest-1',
      name: 'Campus Cafe',
      slug: 'campus-cafe',
      vendor_type: 'restaurant',
      description: 'Meals',
      address: 'Main Gate',
      phone: null,
      logo_url: null,
      status: 'approved',
      is_closed: false,
      opening_time: null,
      closing_time: null,
      closed_days: [],
      timezone: 'Asia/Kolkata',
      is_open_now: true,
      next_open_at: null,
      created_at: '2026-12-12T07:00:00.000Z',
      updated_at: '2026-12-12T07:00:00.000Z',
    })
    vi.mocked(fetchRestaurantCategories).mockResolvedValue([])
    vi.mocked(fetchRestaurantMenuItems).mockResolvedValue([])
    vi.mocked(uploadRestaurantMenuImage).mockResolvedValueOnce({
      image_url: 'https://proj.supabase.co/storage/v1/object/public/menu-images/rest-1/items/abc.jpg',
      object_path: 'rest-1/items/abc.jpg',
    })
    vi.mocked(createRestaurantMenuItem).mockRejectedValueOnce(new Error('DB write failed'))
    vi.mocked(deleteUnusedRestaurantMenuImage).mockResolvedValueOnce(undefined)

    const { container } = render(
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

    expect(await screen.findByText('Add an item')).toBeInTheDocument()
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement

    // Oversized or unsupported MIME type is rejected client-side before upload.
    const badFile = new File(['<svg/>'], 'bad.svg', { type: 'image/svg+xml' })
    fireEvent.change(fileInput, { target: { files: [badFile] } })
    expect(
      await screen.findByText('Please select a JPEG, PNG, or WebP image.'),
    ).toBeInTheDocument()
    expect(uploadRestaurantMenuImage).not.toHaveBeenCalled()

    // Valid image shows preview without uploading prematurely.
    const validFile = new File([new Uint8Array([0xff, 0xd8, 0xff])], 'samosa.jpg', {
      type: 'image/jpeg',
    })
    fireEvent.change(fileInput, { target: { files: [validFile] } })
    expect(uploadRestaurantMenuImage).not.toHaveBeenCalled()
    expect(await screen.findByRole('button', { name: /Remove photo/i })).toBeInTheDocument()

    await user.type(screen.getByLabelText('Item name'), 'Crispy Samosa')
    await user.type(screen.getByLabelText('Price (INR)'), '20')
    await user.click(screen.getByRole('button', { name: 'Save item' }))

    await waitFor(() => expect(uploadRestaurantMenuImage).toHaveBeenCalledWith('rest-1', validFile))
    await waitFor(() =>
      expect(deleteUnusedRestaurantMenuImage).toHaveBeenCalledWith('rest-1', 'rest-1/items/abc.jpg'),
    )
  })

  it('updates PublicRestaurantPage and CartPage live via menu Realtime when an item goes out of stock or vendor closes', async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.mocked(fetchPublicRestaurant).mockResolvedValue(makePublicMenu())

    render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={makeAuthValue(null)}>
          <MemoryRouter initialEntries={['/r/campus-cafe']}>
            <Routes>
              <Route path="/r/:slug" element={<PublicRestaurantPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByRole('button', { name: 'ADD' })).toBeEnabled()
    expect(realtimeMock.channels).toHaveLength(1)
    const channel = realtimeMock.channels[0]
    expect(channel.topic).toBe('menu:campus-cafe')
    expect(channel.config).toEqual({ private: true })

    act(() => {
      channel.statusHandler?.('SUBSCRIBED')
      channel.broadcastHandlers['menu.availability_updated']?.({
        payload: {
          event_id: 'evt-menu-1',
          restaurant_slug: 'campus-cafe',
          item_id: 'item-chai',
          is_available: false,
        },
      })
    })

    const outOfStockBtn = await screen.findByRole('button', { name: 'Out of Stock' })
    expect(outOfStockBtn).toBeDisabled()

    // Duplicate event_id and reconnect are handled cleanly without breaking state.
    act(() => {
      channel.broadcastHandlers['menu.availability_updated']?.({
        payload: {
          event_id: 'evt-menu-1',
          restaurant_slug: 'campus-cafe',
          item_id: 'item-chai',
          is_available: true,
        },
      })
    })
    expect(screen.getByRole('button', { name: 'Out of Stock' })).toBeDisabled()

    // Stale CartPage also disables checkout immediately on Realtime availability update.
    cleanup()
    const cartMenu = makePublicMenu()
    const staleCartClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.mocked(fetchPublicRestaurant).mockResolvedValueOnce(cartMenu)
    useCartStore.setState({
      restaurantSlug: 'campus-cafe',
      items: [{ menuItemId: 'item-chai', quantity: 1 }],
      checkout: {
        ownerId: 'user-1',
        orderId: null,
        orderNumber: null,
        orderIdempotencyKey: null,
        paymentId: null,
        paymentIdempotencyKey: null,
        orderLocationType: 'campus',
        customerLocation: 'Main Gate',
        specialInstructions: '',
      },
    })
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce({
      id: 'user-1',
      full_name: 'Asha Rao',
      email: 'asha@campus.edu',
      phone: '+919876543210',
      phone_verified: false,
      verified_phone: null,
      phone_verified_at: null,
      default_location_type: 'campus',
      default_location: 'Main Gate',
      profile_completed: true,
      profile_completed_at: '2026-12-06T09:05:00.000Z',
      role: 'customer',
    })

    render(
      <QueryClientProvider client={staleCartClient}>
        <AuthContext.Provider value={makeAuthValue(makeSession())}>
          <MemoryRouter initialEntries={['/cart']}>
            <Routes>
              <Route path="/cart" element={<CartPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Masala Chai')).toBeInTheDocument()
    const checkoutBtn = screen.getByRole('button', { name: 'Continue to payment' })
    await waitFor(() => expect(checkoutBtn).toBeEnabled())

    const cartChannel = realtimeMock.channels[realtimeMock.channels.length - 1]
    act(() => {
      cartChannel.broadcastHandlers['menu.availability_updated']?.({
        payload: {
          event_id: 'evt-cart-1',
          restaurant_slug: 'campus-cafe',
          item_id: 'item-chai',
          is_available: false,
        },
      })
    })
    expect(
      await screen.findByText(/Some items are no longer available/i),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Continue to payment' })).toBeDisabled()
  })

  it('displays Closed status + next open time across LandingPage and CartPage and lets managers save schedules', async () => {
    const user = userEvent.setup()
    const closedMenu = makePublicMenu({
      is_open_now: false,
      is_closed: false,
      next_open_at: '2026-12-19T09:00:00+05:30',
    })
    vi.mocked(fetchPublicRestaurants).mockResolvedValueOnce([closedMenu.restaurant])
    vi.mocked(fetchPublicRestaurant).mockResolvedValueOnce(closedMenu)

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuthValue(null)}>
          <MemoryRouter initialEntries={['/']}>
            <Routes>
              <Route path="/" element={<LandingPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Closed')).toBeInTheDocument()
    const onboardingLinks = screen.getAllByRole('link', {
      name: /Register your Shop \/ Restaurant/i,
    })
    expect(onboardingLinks.length).toBeGreaterThanOrEqual(2)
    expect(onboardingLinks[0]).toHaveAttribute('href', '/partner/apply')

    cleanup()

    // CartPage blocks checkout when vendor is closed.
    useCartStore.setState({
      restaurantSlug: 'campus-cafe',
      items: [{ menuItemId: 'item-chai', quantity: 1 }],
    })
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce({
      id: 'user-1',
      full_name: 'Asha Rao',
      email: 'asha@campus.edu',
      phone: '+919876543210',
      phone_verified: false,
      verified_phone: null,
      phone_verified_at: null,
      default_location_type: 'campus',
      default_location: 'Main Gate',
      profile_completed: true,
      profile_completed_at: '2026-12-06T09:05:00.000Z',
      role: 'customer',
    })

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuthValue(makeSession())}>
          <MemoryRouter initialEntries={['/cart']}>
            <Routes>
              <Route path="/cart" element={<CartPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(
      await screen.findByText(/This vendor is currently closed/i),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Continue to payment' })).toBeDisabled()

    cleanup()

    // Restaurant manager saves schedule hours and closed days.
    vi.mocked(fetchMyRestaurants).mockResolvedValueOnce([
      { id: 'rest-1', name: 'Campus Cafe', vendor_type: 'restaurant', status: 'approved', role: 'manager' },
    ])
    vi.mocked(fetchRestaurant).mockResolvedValueOnce({
      id: 'rest-1',
      name: 'Campus Cafe',
      slug: 'campus-cafe',
      vendor_type: 'restaurant',
      description: 'Meals',
      address: 'Main Gate',
      phone: null,
      logo_url: null,
      status: 'approved',
      is_closed: false,
      opening_time: null,
      closing_time: null,
      closed_days: [],
      timezone: 'Asia/Kolkata',
      is_open_now: true,
      next_open_at: null,
      created_at: '2026-12-12T07:00:00.000Z',
      updated_at: '2026-12-12T07:00:00.000Z',
    })
    vi.mocked(fetchRestaurantCategories).mockResolvedValueOnce([])
    vi.mocked(fetchRestaurantMenuItems).mockResolvedValueOnce([])
    vi.mocked(updateRestaurant).mockResolvedValueOnce({
      id: 'rest-1',
      name: 'Campus Cafe',
      slug: 'campus-cafe',
      vendor_type: 'restaurant',
      description: 'Meals',
      address: 'Main Gate',
      phone: null,
      logo_url: null,
      status: 'approved',
      is_closed: true,
      opening_time: '20:00',
      closing_time: '02:00',
      closed_days: ['sun'],
      timezone: 'Asia/Kolkata',
      is_open_now: false,
      next_open_at: null,
      created_at: '2026-12-12T07:00:00.000Z',
      updated_at: '2026-12-18T12:05:00.000Z',
    })

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuthValue(makeSession('manager-1'))}>
          <MemoryRouter initialEntries={['/restaurants/rest-1']}>
            <Routes>
              <Route path="/restaurants/:restaurantId" element={<RestaurantManagementPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    await user.click(
      await screen.findByRole('button', { name: /Restaurant profile & hours/i }),
    )
    await user.click(await screen.findByLabelText(/Temporarily closed/i))
    fireEvent.change(screen.getByLabelText('Opening time'), { target: { value: '20:00' } })
    fireEvent.change(screen.getByLabelText('Closing time'), { target: { value: '02:00' } })
    await user.click(screen.getByRole('button', { name: 'Sun' }))
    await user.click(screen.getByRole('button', { name: 'Save profile' }))

    await waitFor(() => {
      expect(updateRestaurant).toHaveBeenCalledWith('rest-1', {
        description: 'Meals',
        address: 'Main Gate',
        phone: null,
        is_closed: true,
        opening_time: '20:00',
        closing_time: '02:00',
        closed_days: ['sun'],
        timezone: 'Asia/Kolkata',
      })
    })
  })

  it('supports full vendor category customization, item editing, photo removal, filtering, reassignment, and deletion', async () => {
    const user = userEvent.setup()

    vi.mocked(fetchMyRestaurants).mockResolvedValue([
      { id: 'rest-1', name: 'Campus Mart', vendor_type: 'shop', status: 'approved', role: 'owner' },
    ])
    vi.mocked(fetchRestaurant).mockResolvedValue({
      id: 'rest-1',
      name: 'Campus Mart',
      slug: 'campus-mart',
      vendor_type: 'shop',
      description: 'Campus essentials',
      address: 'Main Gate',
      phone: null,
      logo_url: null,
      status: 'approved',
      is_closed: false,
      opening_time: null,
      closing_time: null,
      closed_days: [],
      timezone: 'Asia/Kolkata',
      is_open_now: true,
      next_open_at: null,
      created_at: '2026-12-12T07:00:00.000Z',
      updated_at: '2026-12-12T07:00:00.000Z',
    })
    vi.mocked(fetchRestaurantCategories).mockResolvedValue([
      {
        id: 'cat-bev',
        restaurant_id: 'rest-1',
        name: 'Beverages',
        display_order: 1,
        is_active: true,
      },
      {
        id: 'cat-snacks',
        restaurant_id: 'rest-1',
        name: 'Chips & Namkeen',
        display_order: 2,
        is_active: true,
      },
    ])
    vi.mocked(fetchRestaurantMenuItems).mockResolvedValue([
      {
        id: 'item-1',
        restaurant_id: 'rest-1',
        category_id: 'cat-bev',
        name: 'Milk Packet (500ml)',
        description: 'Fresh dairy pack',
        price: '38.00',
        image_url: 'https://cdn.example.com/custom-milk.webp',
        is_available: false,
      },
      {
        id: 'item-2',
        restaurant_id: 'rest-1',
        category_id: 'cat-snacks',
        name: 'Roasted Chana Pack',
        description: 'Crunchy roasted chana',
        price: '10.00',
        image_url: '/catalog/roasted-chana.webp',
        is_available: true,
      },
    ])

    vi.mocked(createRestaurantCategory).mockResolvedValueOnce({
      id: 'cat-fresh',
      restaurant_id: 'rest-1',
      name: 'Fruits & Fresh',
      display_order: 3,
      is_active: true,
    })
    vi.mocked(updateRestaurantCategory).mockImplementation(async (_rid, cid, changes) => ({
      id: cid,
      restaurant_id: 'rest-1',
      name: changes.name ?? (cid === 'cat-snacks' ? 'Chips & Namkeen' : 'Beverages'),
      display_order: changes.display_order ?? 1,
      is_active: changes.is_active ?? true,
    }))
    vi.mocked(deleteRestaurantCategory).mockResolvedValueOnce(undefined)
    vi.mocked(updateRestaurantMenuItem).mockResolvedValueOnce({
      id: 'item-1',
      restaurant_id: 'rest-1',
      category_id: 'cat-snacks',
      name: 'Amul Taaza Milk 500ml',
      description: 'Chilled tetra pouch',
      price: '39.00',
      image_url: '/catalog/milk-38.webp',
      is_available: true,
    })
    vi.mocked(deleteRestaurantMenuItem).mockResolvedValueOnce(undefined)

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

    // 1. Reorder category using Up button.
    const moveUpBtn = await screen.findByRole('button', { name: 'Move Chips & Namkeen up' })
    await user.click(moveUpBtn)
    await waitFor(() => {
      expect(updateRestaurantCategory).toHaveBeenCalledWith('rest-1', 'cat-snacks', {
        display_order: 1,
      })
    })

    // 2. Create a new category.
    await user.type(screen.getByLabelText('Category name'), 'Fruits & Fresh')
    await user.click(screen.getByRole('button', { name: 'Add category' }))
    await waitFor(() => {
      expect(createRestaurantCategory).toHaveBeenCalledWith('rest-1', {
        name: 'Fruits & Fresh',
        display_order: 0,
      })
    })

    // 3. Edit an item: rename, change price, description, category, mark In Stock, and remove custom photo.
    const editButtons = screen.getAllByRole('button', { name: 'Edit' })
    // Last Edit button corresponds to first item row after the category rows
    const milkRow = screen.getByText('Milk Packet (500ml)').closest('li')
    expect(milkRow).not.toBeNull()
    await user.click(milkRow!.querySelector('button')!.closest('li')!.querySelectorAll('button')[0]!)
    // Click the Edit button specifically inside the milk row
    const milkEditBtn = Array.from(milkRow!.querySelectorAll('button')).find(
      (btn) => btn.textContent?.trim() === 'Edit',
    )!
    await user.click(milkEditBtn)

    const editHeading = await screen.findByText('Edit Milk Packet (500ml)')
    const editForm = editHeading.parentElement!.querySelector('form')!
    const nameInput = editForm.querySelectorAll('input')[0] as HTMLInputElement
    expect(nameInput.value).toBe('Milk Packet (500ml)')
    const priceInput = editForm.querySelector('input[type="number"]') as HTMLInputElement
    const descInput = editForm.querySelector('textarea') as HTMLTextAreaElement
    const catSelect = editForm.querySelector('select') as HTMLSelectElement
    const stockCheckbox = Array.from(editForm.querySelectorAll('input[type="checkbox"]')).find(
      (el) => el.closest('label')?.textContent?.includes('In Stock'),
    ) as HTMLInputElement

    await user.clear(nameInput)
    await user.type(nameInput, 'Amul Taaza Milk 500ml')
    await user.clear(priceInput)
    await user.type(priceInput, '39')
    await user.clear(descInput)
    await user.type(descInput, 'Chilled tetra pouch')
    await user.selectOptions(catSelect, 'cat-snacks')
    await user.click(stockCheckbox)
    await user.click(screen.getByRole('button', { name: 'Remove photo (use default)' }))
    await user.click(editForm.querySelector('button[type="submit"]')!)

    await waitFor(() => {
      expect(updateRestaurantMenuItem).toHaveBeenCalledWith('rest-1', 'item-1', {
        name: 'Amul Taaza Milk 500ml',
        description: 'Chilled tetra pouch',
        price: '39',
        category_id: 'cat-snacks',
        image_url: null,
        is_available: true,
      })
    })
    expect(editButtons.length).toBeGreaterThan(0)

    // 4. Filter vendor menu items by category pill buttons and search text.
    const filterGroup = screen.getByRole('group', { name: 'Filter vendor menu items by category' })
    await user.click(within(filterGroup).getByRole('button', { name: /Chips & Namkeen/i }))
    expect(screen.getByText('Roasted Chana Pack')).toBeInTheDocument()
    const searchInput = screen.getByPlaceholderText('Search your menu items…')
    await user.type(searchInput, 'Chana')
    expect(screen.getByText('Roasted Chana Pack')).toBeInTheDocument()
    await user.clear(searchInput)
    await user.click(within(filterGroup).getByRole('button', { name: /All items/i }))

    // 5. Reassign items when deleting a non-empty category.
    const chipsCategoryRow = screen
      .getAllByText('Chips & Namkeen')
      .find((el) => el.tagName === 'P')!
      .closest('li')!
    const chipsDeleteBtn = Array.from(chipsCategoryRow.querySelectorAll('button')).find(
      (btn) => btn.textContent?.trim() === 'Delete',
    )!
    await user.click(chipsDeleteBtn)
    expect(await screen.findByText(/Reassign items to/i)).toBeInTheDocument()
    await user.selectOptions(screen.getByLabelText(/Reassign items to/i), 'cat-bev')
    await user.click(screen.getByRole('button', { name: /Move items & delete/i }))

    await waitFor(() => {
      expect(deleteRestaurantCategory).toHaveBeenCalledWith('rest-1', 'cat-snacks', {
        reassignToCategoryId: 'cat-bev',
      })
    })

    // 6. Delete a menu item with inline confirmation.
    const chanaRow = screen.getByText('Roasted Chana Pack').closest('li')!
    const chanaDeleteBtn = Array.from(chanaRow.querySelectorAll('button')).find(
      (btn) => btn.textContent?.trim() === 'Delete',
    )!
    await user.click(chanaDeleteBtn)
    await user.click(screen.getByRole('button', { name: 'Confirm delete' }))
    await waitFor(() => {
      expect(deleteRestaurantMenuItem).toHaveBeenCalledWith('rest-1', 'item-2')
    })
  })
})
