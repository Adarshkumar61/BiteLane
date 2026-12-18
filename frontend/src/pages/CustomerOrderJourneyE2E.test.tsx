import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@supabase/supabase-js'
import { AuthContext, type AuthContextValue } from '@/auth/AuthContext'
import { CartPage } from '@/pages/CartPage'
import { CustomerOrdersPage } from '@/pages/CustomerOrdersPage'
import { LandingPage } from '@/pages/LandingPage'
import { PublicRestaurantPage } from '@/pages/PublicRestaurantPage'
import { RestaurantOrdersPage } from '@/pages/RestaurantOrdersPage'
import {
  acceptRestaurantOrder,
  createOrder,
  fetchCurrentProfile,
  fetchMyOrderPickupCode,
  fetchMyOrders,
  fetchMyRestaurants,
  fetchOrder,
  fetchPaymentAttempt,
  fetchPublicRestaurant,
  fetchPublicRestaurants,
  fetchPushStatus,
  fetchRestaurant,
  fetchRestaurantOrders,
  prepareRestaurantOrder,
  readyRestaurantOrder,
  startPaymentAttempt,
  verifyPaymentAttempt,
  verifyRestaurantOrderPickup,
} from '@/lib/api'
import { loadRazorpayCheckout, openRazorpayCheckout } from '@/lib/razorpay-checkout'
import { useCartStore } from '@/stores/cart-store'
import type {
  CustomerOrder,
  CustomerPickupCode,
  PaymentAttempt,
  Profile,
  PublicRestaurant,
  PublicRestaurantMenu,
  RestaurantOrder,
} from '@/types'

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    acceptRestaurantOrder: vi.fn(),
    createOrder: vi.fn(),
    fetchCurrentProfile: vi.fn(),
    fetchMyOrderPickupCode: vi.fn(),
    fetchMyOrders: vi.fn(),
    fetchMyRestaurants: vi.fn(),
    fetchOrder: vi.fn(),
    fetchPaymentAttempt: vi.fn(),
    fetchPublicRestaurant: vi.fn(),
    fetchPublicRestaurants: vi.fn(),
    fetchPushStatus: vi.fn(),
    fetchRestaurant: vi.fn(),
    fetchRestaurantOrders: vi.fn(),
    prepareRestaurantOrder: vi.fn(),
    readyRestaurantOrder: vi.fn(),
    startPaymentAttempt: vi.fn(),
    verifyPaymentAttempt: vi.fn(),
    verifyRestaurantOrderPickup: vi.fn(),
  }
})

vi.mock('@/lib/razorpay-checkout', () => ({
  loadRazorpayCheckout: vi.fn().mockResolvedValue(undefined),
  openRazorpayCheckout: vi.fn(),
}))

vi.mock('@/hooks/useOrderRealtime', () => ({
  useOrderRealtime: () => 'connected',
}))

vi.mock('@/hooks/useRepeatingOrderAlert', () => ({
  useRepeatingOrderAlert: () => ({
    soundEnabled: false,
    enableSound: vi.fn(),
    muteSound: vi.fn(),
  }),
}))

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
      user_metadata: { full_name: userId },
      aud: 'authenticated',
      created_at: '2026-12-12T07:00:00.000Z',
      email: `${userId}@example.com`,
    },
  }
}

function makeAuth(session: Session | null): AuthContextValue {
  return {
    session,
    loading: false,
    isConfigured: true,
    initializationError: null,
    signInWithGoogle: vi.fn(),
    signOut: vi.fn(),
  }
}

const customerProfile: Profile = {
  id: 'cust-e2e',
  full_name: 'Asha Rao',
  email: 'asha@example.com',
  phone: '+919876543210',
  phone_verified: false,
  verified_phone: null,
  phone_verified_at: null,
  default_location_type: 'campus',
  default_location: 'University Main Gate',
  profile_completed: true,
  profile_completed_at: '2026-12-12T07:01:00.000Z',
  has_restaurant_access: false,
  role: 'customer',
}

const publicVendors: PublicRestaurant[] = [
  {
    name: 'Hostel Tuck Shop',
    slug: 'hostel-tuck-shop',
    vendor_type: 'shop',
    description: 'Night Maggi, chai & snacks',
    address: 'Hostel 4',
    logo_url: null,
  },
  {
    name: 'Campus Bistro',
    slug: 'campus-bistro',
    vendor_type: 'restaurant',
    description: 'Rice bowls and beverages',
    address: 'Student Union',
    logo_url: null,
  },
]

const shopMenu: PublicRestaurantMenu = {
  restaurant: publicVendors[0],
  categories: [
    {
      name: 'Maggi, Chai & Hot Snacks',
      display_order: 2,
      items: [
        {
          id: 'item-maggi',
          name: 'Hot Prepared Masala Maggi',
          description: 'Steaming hot masala Maggi',
          price: '40.00',
          image_url: null,
          is_available: true,
        },
        {
          id: 'item-chai',
          name: 'Masala Chai',
          description: 'Fresh brewed spiced tea',
          price: '10.00',
          image_url: null,
          is_available: false,
        },
      ],
    },
  ],
  uncategorized_items: [],
}

describe('Phase J end-to-end customer order journey (mocked Razorpay)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    useCartStore.getState().resetCheckout()
    useCartStore.getState().clearCart()
    vi.mocked(fetchPushStatus).mockResolvedValue({
      push_configured: false,
      vapid_public_key: null,
      active_subscription_count: 0,
    })
  })

  afterEach(() => {
    cleanup()
    localStorage.clear()
    useCartStore.getState().resetCheckout()
    useCartStore.getState().clearCart()
  })

  it('completes full Campus journey from discovery -> menu -> cart -> Razorpay -> accept -> preparing -> ready -> pickup verification -> completed', async () => {
    const user = userEvent.setup()

    // In-memory stateful simulation across Customer, Restaurant, and API boundaries.
    let orderState: {
      customerOrder: CustomerOrder
      restaurantOrder: RestaurantOrder
      pickupCode: CustomerPickupCode
    } | null = null

    vi.mocked(fetchPublicRestaurants).mockResolvedValue(publicVendors)
    vi.mocked(fetchPublicRestaurant).mockResolvedValue(shopMenu)
    vi.mocked(fetchCurrentProfile).mockResolvedValue(customerProfile)

    const deadlineIso = new Date(Date.now() + 15 * 60_000).toISOString()
    const createdIso = new Date(Date.now() - 60_000).toISOString()
    let verified = false
    const pendingAttempt: PaymentAttempt = {
      id: 'pay-e2e-1',
      order_id: 'ord-e2e-1',
      attempt_status: 'pending',
      order_status: 'pending_acceptance',
      order_payment_status: 'pending',
      amount: '80.00',
      currency: 'INR',
      expires_at: deadlineIso,
      checkout: {
        key: 'rzp_test_public',
        order_id: 'order_rzp_e2e_1',
        amount: 8000,
        currency: 'INR',
      },
      requires_reconciliation: false,
      message: null,
    }
    const successAttempt: PaymentAttempt = {
      ...pendingAttempt,
      attempt_status: 'success',
      order_payment_status: 'success',
    }

    vi.mocked(createOrder).mockImplementationOnce(async (payload) => {
      const baseItems = [
        {
          menu_item_id: 'item-maggi',
          item_name: 'Hot Prepared Masala Maggi',
          unit_price: '40.00',
          quantity: payload.items[0].quantity,
          line_total: '80.00',
        },
      ]
      orderState = {
        customerOrder: {
          id: 'ord-e2e-1',
          order_number: 'BL-E2E01',
          restaurant: { name: 'Hostel Tuck Shop', slug: 'hostel-tuck-shop' },
          subtotal: '80.00',
          commission_amount: '4.00',
          restaurant_amount: '76.00',
          total_amount: '80.00',
          order_status: 'pending_acceptance',
          payment_status: 'pending',
          order_location_type: payload.order_location_type,
          customer_location: payload.customer_location,
          special_instructions: payload.special_instructions ?? null,
          created_at: createdIso,
          updated_at: createdIso,
          acceptance_deadline_at: deadlineIso,
          items: baseItems,
        },
        restaurantOrder: {
          id: 'ord-e2e-1',
          order_number: 'BL-E2E01',
          restaurant_id: 'rest-shop-1',
          total_amount: '80.00',
          order_status: 'pending_acceptance',
          payment_status: 'pending',
          order_location_type: payload.order_location_type,
          customer_location: payload.customer_location,
          special_instructions: payload.special_instructions ?? null,
          created_at: createdIso,
          updated_at: createdIso,
          acceptance_deadline_at: deadlineIso,
          pickup_expires_at: null,
          pickup_redeemed_at: null,
          pickup_locked_until: null,
          pickup_disabled_at: null,
          pickup_failed_attempts: 0,
          pickup_reissued_at: null,
          pickup_reissue_count: 0,
          items: [
            {
              item_name: 'Hot Prepared Masala Maggi',
              unit_price: '40.00',
              quantity: payload.items[0].quantity,
              line_total: '80.00',
            },
          ],
        },
        pickupCode: {
          order_id: 'ord-e2e-1',
          order_number: 'BL-E2E01',
          order_status: 'pending_acceptance',
          pickup_code: null,
          expires_at: null,
          redeemed_at: null,
          disabled: false,
          reissued_at: null,
        },
      }
      return orderState.customerOrder
    })

    vi.mocked(startPaymentAttempt).mockResolvedValueOnce(pendingAttempt)
    vi.mocked(fetchPaymentAttempt).mockImplementation(async () =>
      verified ? successAttempt : pendingAttempt,
    )
    vi.mocked(verifyPaymentAttempt).mockImplementationOnce(async () => {
      verified = true
      if (orderState) {
        orderState.customerOrder = { ...orderState.customerOrder, payment_status: 'success' }
        orderState.restaurantOrder = { ...orderState.restaurantOrder, payment_status: 'success' }
      }
      return successAttempt
    })
    vi.mocked(openRazorpayCheckout).mockImplementationOnce((options) => {
      options.handler({
        razorpay_order_id: options.order_id,
        razorpay_payment_id: 'pay_rzp_e2e_1',
        razorpay_signature: 'a'.repeat(64),
      })
    })

    // 1. Public discovery -> filter -> open menu -> add available Maggi -> go to Cart.
    const customerRouterView = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuth(makeSession('cust-e2e'))}>
          <MemoryRouter initialEntries={['/']}>
            <Routes>
              <Route path="/" element={<LandingPage />} />
              <Route path="/r/:slug" element={<PublicRestaurantPage />} />
              <Route path="/cart" element={<CartPage />} />
              <Route path="/orders" element={<CustomerOrdersPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Hostel Tuck Shop')).toBeInTheDocument()
    await user.click(screen.getByRole('tab', { name: /^Shops \(1\)/i }))
    await user.click(screen.getByRole('link', { name: /View menu & order/i }))

    expect(await screen.findByText('Hot Prepared Masala Maggi')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Out of Stock' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'ADD' }))
    await user.click(
      screen.getByRole('button', {
        name: 'Increase quantity of Hot Prepared Masala Maggi',
      }),
    )
    expect(useCartStore.getState().items).toEqual([{ menuItemId: 'item-maggi', quantity: 2 }])

    await user.click(
      within(screen.getByRole('region', { name: 'Cart summary' })).getByRole('link', {
        name: /View Cart/i,
      }),
    )
    expect(await screen.findByText('Your cart')).toBeInTheDocument()
    expect((await screen.findAllByText('₹80.00')).length).toBeGreaterThanOrEqual(1)

    // Verify profile default "University Main Gate" is NOT automatically filled for the order.
    expect(
      screen.getByText('Select Campus or Outside Campus to enter your pickup location.'),
    ).toBeInTheDocument()
    await user.click(screen.getByRole('radio', { name: 'Campus' }))
    expect(screen.getByText('Campus pickup point: Main Gate')).toBeInTheDocument()
    expect(
      within(screen.getByTestId('campus-location-panel')).queryByRole('textbox'),
    ).not.toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Special instructions (optional)'), {
      target: { value: 'Extra masala packet' },
    })

    await user.click(screen.getByRole('button', { name: 'Continue to payment' }))
    expect(await screen.findByText('Payment verified')).toBeInTheDocument()
    expect(loadRazorpayCheckout).toHaveBeenCalledTimes(1)
    expect(createOrder).toHaveBeenCalledWith(
      {
        restaurant_slug: 'hostel-tuck-shop',
        items: [{ menu_item_id: 'item-maggi', quantity: 2 }],
        order_location_type: 'campus',
        customer_location: 'Main Gate',
        special_instructions: 'Extra masala packet',
      },
      expect.any(String),
    )

    customerRouterView.unmount()

    // 2. Restaurant staff workflow: receive paid order -> accept -> preparing -> ready -> verify pickup code.
    vi.mocked(fetchMyRestaurants).mockResolvedValue([
      {
        id: 'rest-shop-1',
        name: 'Hostel Tuck Shop',
        vendor_type: 'shop',
        status: 'approved',
        role: 'staff',
      },
    ])
    vi.mocked(fetchRestaurant).mockResolvedValue({
      id: 'rest-shop-1',
      name: 'Hostel Tuck Shop',
      slug: 'hostel-tuck-shop',
      vendor_type: 'shop',
      description: 'Night Maggi, chai & snacks',
      address: 'Hostel 4',
      phone: null,
      logo_url: null,
      status: 'approved',
      created_at: '2026-12-12T07:00:00.000Z',
      updated_at: '2026-12-12T07:00:00.000Z',
    })
    vi.mocked(fetchRestaurantOrders).mockImplementation(async () =>
      orderState ? [orderState.restaurantOrder] : [],
    )
    vi.mocked(acceptRestaurantOrder).mockImplementationOnce(async () => {
      orderState!.restaurantOrder = {
        ...orderState!.restaurantOrder,
        order_status: 'accepted',
      }
      orderState!.customerOrder = {
        ...orderState!.customerOrder,
        order_status: 'accepted',
      }
      return orderState!.restaurantOrder
    })
    vi.mocked(prepareRestaurantOrder).mockImplementationOnce(async () => {
      orderState!.restaurantOrder = {
        ...orderState!.restaurantOrder,
        order_status: 'preparing',
      }
      orderState!.customerOrder = {
        ...orderState!.customerOrder,
        order_status: 'preparing',
      }
      return orderState!.restaurantOrder
    })
    vi.mocked(readyRestaurantOrder).mockImplementationOnce(async () => {
      const pickupExpiryIso = new Date(Date.now() + 24 * 60 * 60_000).toISOString()
      orderState!.restaurantOrder = {
        ...orderState!.restaurantOrder,
        order_status: 'ready_for_pickup',
        pickup_expires_at: pickupExpiryIso,
      }
      orderState!.customerOrder = {
        ...orderState!.customerOrder,
        order_status: 'ready_for_pickup',
        pickup_code: '4729',
        pickup_code_expires_at: pickupExpiryIso,
      }
      orderState!.pickupCode = {
        order_id: 'ord-e2e-1',
        order_number: 'BL-E2E01',
        order_status: 'ready_for_pickup',
        pickup_code: '4729',
        expires_at: pickupExpiryIso,
        redeemed_at: null,
        disabled: false,
        reissued_at: null,
      }
      return orderState!.restaurantOrder
    })
    vi.mocked(verifyRestaurantOrderPickup).mockImplementation(async (_rid, _oid, code) => {
      if (code !== '4729') {
        throw new Error('Invalid pickup code.')
      }
      orderState!.restaurantOrder = {
        ...orderState!.restaurantOrder,
        order_status: 'completed',
        pickup_redeemed_at: '2026-12-12T07:10:00.000Z',
      }
      orderState!.customerOrder = {
        ...orderState!.customerOrder,
        order_status: 'completed',
        pickup_code: null,
        pickup_code_redeemed_at: '2026-12-12T07:10:00.000Z',
      }
      return orderState!.restaurantOrder
    })

    const staffView = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuth(makeSession('staff-e2e'))}>
          <MemoryRouter initialEntries={['/restaurants/rest-shop-1/orders']}>
            <Routes>
              <Route path="/restaurants/:restaurantId/orders" element={<RestaurantOrdersPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByRole('heading', { name: 'BL-E2E01' })).toBeInTheDocument()
    expect(screen.getAllByText('CAMPUS').length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText('Main Gate').length).toBeGreaterThanOrEqual(1)
    expect(screen.getByText('Customer note: Extra masala packet')).toBeInTheDocument()
    expect(screen.queryByText('+919876543210')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Force Complete/i })).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Accept order' }))
    await user.click(await screen.findByRole('button', { name: 'Mark preparing' }))
    await user.click(await screen.findByRole('button', { name: 'Mark ready for pickup' }))
    expect(await screen.findByLabelText('Four-digit pickup code')).toBeInTheDocument()

    // 3. Customer views ready pickup code before handoff.
    vi.mocked(fetchMyOrders).mockImplementation(async () =>
      orderState ? [orderState.customerOrder] : [],
    )
    vi.mocked(fetchOrder).mockImplementation(async () => orderState!.customerOrder)
    vi.mocked(fetchMyOrderPickupCode).mockImplementation(async () => orderState!.pickupCode)

    staffView.unmount()

    const customerReadyView = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuth(makeSession('cust-e2e'))}>
          <MemoryRouter initialEntries={['/orders']}>
            <CustomerOrdersPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('4729')).toBeInTheDocument()
    expect(screen.getByText('Campus pickup')).toBeInTheDocument()
    expect(screen.getByText('Main Gate')).toBeInTheDocument()
    customerReadyView.unmount()

    // 4. Staff verifies pickup code (reject wrong code first, then verify 4729).
    const staffVerifyView = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuth(makeSession('staff-e2e'))}>
          <MemoryRouter initialEntries={['/restaurants/rest-shop-1/orders']}>
            <Routes>
              <Route path="/restaurants/:restaurantId/orders" element={<RestaurantOrdersPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    const codeInput = await screen.findByLabelText('Four-digit pickup code')
    fireEvent.change(codeInput, { target: { value: '1111' } })
    await user.click(screen.getByRole('button', { name: 'Verify & complete pickup' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid pickup code.')

    fireEvent.change(screen.getByLabelText('Four-digit pickup code'), {
      target: { value: '4729' },
    })
    await user.click(screen.getByRole('button', { name: 'Verify & complete pickup' }))
    expect(
      await screen.findByText(/Order BL-E2E01 pickup verified and marked completed\./i),
    ).toBeInTheDocument()
    staffVerifyView.unmount()

    // 5. Customer refreshes and sees Order completed.
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuth(makeSession('cust-e2e'))}>
          <MemoryRouter initialEntries={['/orders']}>
            <CustomerOrdersPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
    expect(await screen.findByText('Order completed')).toBeInTheDocument()
  })

  it('completes Outside Campus checkout with trimmed landmark, special instructions, and Razorpay verification', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchPublicRestaurant).mockResolvedValue(shopMenu)
    vi.mocked(fetchCurrentProfile).mockResolvedValue(customerProfile)
    useCartStore.getState().addItem('hostel-tuck-shop', 'item-maggi')

    const createdOutsideOrder: CustomerOrder = {
      id: 'ord-outside-e2e',
      order_number: 'BL-OUT-E2E',
      restaurant: { name: 'Hostel Tuck Shop', slug: 'hostel-tuck-shop' },
      subtotal: '40.00',
      commission_amount: '2.00',
      restaurant_amount: '38.00',
      total_amount: '40.00',
      order_status: 'pending_acceptance',
      payment_status: 'pending',
      order_location_type: 'outside',
      customer_location: 'Opposite East Gate, Near Medical Store',
      special_instructions: 'Ring bell once',
      created_at: '2026-12-12T07:20:00.000Z',
      updated_at: '2026-12-12T07:20:00.000Z',
      items: [],
    }
    const pendingAttempt: PaymentAttempt = {
      id: 'pay-outside-1',
      order_id: 'ord-outside-e2e',
      attempt_status: 'pending',
      order_status: 'pending_acceptance',
      order_payment_status: 'pending',
      amount: '40.00',
      currency: 'INR',
      expires_at: '2026-12-12T07:35:00.000Z',
      checkout: {
        key: 'rzp_test_public',
        order_id: 'order_rzp_outside_1',
        amount: 4000,
        currency: 'INR',
      },
      requires_reconciliation: false,
      message: null,
    }
    const successAttempt: PaymentAttempt = {
      ...pendingAttempt,
      attempt_status: 'success',
      order_payment_status: 'success',
    }
    let verified = false
    vi.mocked(createOrder).mockResolvedValueOnce(createdOutsideOrder)
    vi.mocked(startPaymentAttempt).mockResolvedValueOnce(pendingAttempt)
    vi.mocked(fetchPaymentAttempt).mockImplementation(async () =>
      verified ? successAttempt : pendingAttempt,
    )
    vi.mocked(verifyPaymentAttempt).mockImplementationOnce(async () => {
      verified = true
      return successAttempt
    })
    vi.mocked(openRazorpayCheckout).mockImplementationOnce((options) => {
      options.handler({
        razorpay_order_id: options.order_id,
        razorpay_payment_id: 'pay_rzp_outside_1',
        razorpay_signature: 'b'.repeat(64),
      })
    })

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuth(makeSession('cust-e2e'))}>
          <MemoryRouter initialEntries={['/cart']}>
            <Routes>
              <Route path="/cart" element={<CartPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Hot Prepared Masala Maggi')).toBeInTheDocument()
    await user.click(screen.getByRole('radio', { name: 'Outside Campus' }))
    fireEvent.change(
      screen.getByLabelText('Where outside campus should the restaurant meet you?'),
      { target: { value: '  Opposite East Gate, Near Medical Store  ' } },
    )
    fireEvent.change(screen.getByLabelText('Special instructions (optional)'), {
      target: { value: '  Ring bell once  ' },
    })

    await user.click(screen.getByRole('button', { name: 'Continue to payment' }))
    expect(await screen.findByText('Payment verified')).toBeInTheDocument()
    expect(createOrder).toHaveBeenCalledWith(
      {
        restaurant_slug: 'hostel-tuck-shop',
        items: [{ menu_item_id: 'item-maggi', quantity: 1 }],
        order_location_type: 'outside',
        customer_location: 'Opposite East Gate, Near Medical Store',
        special_instructions: 'Ring bell once',
      },
      expect.any(String),
    )
  })
})
