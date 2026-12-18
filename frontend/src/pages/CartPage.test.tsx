import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@supabase/supabase-js'
import { AuthContext, type AuthContextValue } from '@/auth/AuthContext'
import { CartPage } from '@/pages/CartPage'
import {
  createOrder,
  fetchCurrentProfile,
  fetchOrder,
  fetchPaymentAttempt,
  fetchPublicRestaurant,
  startPaymentAttempt,
  verifyPaymentAttempt,
} from '@/lib/api'
import { loadRazorpayCheckout, openRazorpayCheckout } from '@/lib/razorpay-checkout'
import { useCartStore } from '@/stores/cart-store'
import type { CustomerOrder, PaymentAttempt, Profile, PublicRestaurantMenu } from '@/types'

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    createOrder: vi.fn(),
    fetchCurrentProfile: vi.fn(),
    fetchOrder: vi.fn(),
    fetchPaymentAttempt: vi.fn(),
    fetchPublicRestaurant: vi.fn(),
    startPaymentAttempt: vi.fn(),
    verifyPaymentAttempt: vi.fn(),
  }
})

vi.mock('@/lib/razorpay-checkout', () => ({
  loadRazorpayCheckout: vi.fn().mockResolvedValue(undefined),
  openRazorpayCheckout: vi.fn(),
}))

const customerSession: Session = {
  access_token: 'test-access-token',
  refresh_token: 'test-refresh-token',
  expires_in: 3600,
  expires_at: 1_900_000_000,
  token_type: 'bearer',
  user: {
    id: 'customer-1',
    app_metadata: {},
    user_metadata: { full_name: 'Asha Rao' },
    aud: 'authenticated',
    created_at: '2026-01-01T00:00:00.000Z',
    phone: '+919876543210',
    phone_confirmed_at: '2026-12-01T10:00:00.000Z',
  },
}

const sampleMenu: PublicRestaurantMenu = {
  restaurant: {
    name: 'Campus Cafe',
    slug: 'campus-cafe',
    description: 'Fresh meals on campus',
    address: 'Student Union',
    logo_url: null,
  },
  categories: [
    {
      name: 'Meals',
      display_order: 1,
      items: [
        {
          id: 'item-1',
          name: 'Veg Bowl',
          description: 'Warm rice bowl',
          price: '80.00',
          image_url: null,
        },
        {
          id: 'item-2',
          name: 'Masala Chai',
          description: 'Hot spiced tea',
          price: '20.00',
          image_url: null,
        },
      ],
    },
  ],
  uncategorized_items: [],
}

const completeCustomerProfile: Profile = {
  id: 'customer-1',
  full_name: 'Asha Rao',
  email: 'asha@example.com',
  phone: '+919876543210',
  phone_verified: false,
  verified_phone: null,
  phone_verified_at: null,
  default_location_type: 'campus',
  default_location: 'Main Gate',
  profile_completed: true,
  profile_completed_at: '2026-12-06T09:00:00.000Z',
  role: 'customer',
}

function renderCartPage(session: Session | null = customerSession) {
  const authValue: AuthContextValue = {
    session,
    loading: false,
    isConfigured: true,
    initializationError: null,
    signInWithGoogle: vi.fn(),
    signOut: vi.fn(),
  }
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <AuthContext.Provider value={authValue}>
        <MemoryRouter>
          <CartPage />
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

describe('CartPage pickup location and checkout safety', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.resetAllMocks()
    useCartStore.getState().resetCheckout()
    useCartStore.getState().clearCart()
    useCartStore.getState().addItem('campus-cafe', 'item-1')
    vi.mocked(fetchPublicRestaurant).mockResolvedValue(sampleMenu)
    vi.mocked(fetchCurrentProfile).mockResolvedValue(completeCustomerProfile)
    vi.mocked(loadRazorpayCheckout).mockResolvedValue(undefined)
    let uuidSeq = 0
    vi.stubGlobal('crypto', {
      randomUUID: vi.fn(() => `idem-key-${++uuidSeq}`),
    })
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('displays distinct Campus and Outside Campus interfaces when selected and switched', async () => {
    const user = userEvent.setup()
    renderCartPage()

    expect(await screen.findByText('Veg Bowl')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Clear cart' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Remove' })).toBeEnabled()
    const increaseButton = screen.getByRole('button', { name: 'Increase quantity of Veg Bowl' })
    const decreaseButton = screen.getByRole('button', { name: 'Decrease quantity of Veg Bowl' })
    expect(increaseButton).toBeEnabled()
    await user.click(increaseButton)
    expect(useCartStore.getState().items[0].quantity).toBe(2)
    expect(decreaseButton).toBeEnabled()
    await user.click(decreaseButton)
    expect(useCartStore.getState().items[0].quantity).toBe(1)

    expect(screen.queryByTestId('campus-location-panel')).not.toBeInTheDocument()
    expect(screen.queryByTestId('outside-location-panel')).not.toBeInTheDocument()

    await user.click(screen.getByRole('radio', { name: 'Campus' }))
    const campusPanel = screen.getByTestId('campus-location-panel')
    expect(campusPanel).toBeInTheDocument()
    expect(screen.getByText('Campus pickup point: Main Gate')).toBeInTheDocument()
    expect(within(campusPanel).queryByRole('textbox')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Hostel Block' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Academic Block' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Library Courtyard' })).not.toBeInTheDocument()

    await user.click(screen.getByRole('radio', { name: 'Outside Campus' }))
    expect(screen.queryByTestId('campus-location-panel')).not.toBeInTheDocument()
    expect(screen.getByTestId('outside-location-panel')).toBeInTheDocument()
    const outsideInput = screen.getByLabelText(
      'Where outside campus should the restaurant meet you?',
    )
    expect(outsideInput.tagName).toBe('TEXTAREA')
    expect(outsideInput).toHaveValue('')

    await user.click(screen.getByRole('radio', { name: 'Campus' }))
    expect(screen.getByTestId('campus-location-panel')).toBeInTheDocument()
    expect(screen.getByText('Campus pickup point: Main Gate')).toBeInTheDocument()
    expect(screen.queryByTestId('outside-location-panel')).not.toBeInTheDocument()
    expect(useCartStore.getState().checkout.customerLocation).toBe('Main Gate')
  })

  it('defaults Campus to fixed Main Gate, rejects blank Outside Campus, and sends selected location to createOrder', async () => {
    const user = userEvent.setup()
    const createdOrder: CustomerOrder = {
      id: 'order-1',
      order_number: 'BL-ORDER1',
      restaurant: { name: 'Campus Cafe', slug: 'campus-cafe' },
      subtotal: '80.00',
      commission_amount: '4.00',
      restaurant_amount: '76.00',
      total_amount: '80.00',
      order_status: 'pending_acceptance',
      payment_status: 'pending',
      order_location_type: 'campus',
      customer_location: 'Main Gate',
      special_instructions: null,
      created_at: '2026-12-05T10:00:00Z',
      updated_at: '2026-12-05T10:00:00Z',
      items: [],
    }
    const pendingAttempt: PaymentAttempt = {
      id: 'pay-1',
      order_id: 'order-1',
      attempt_status: 'pending',
      order_status: 'pending_acceptance',
      order_payment_status: 'pending',
      amount: '80.00',
      currency: 'INR',
      expires_at: '2026-12-05T10:10:00Z',
      checkout: {
        key: 'rzp_test_key',
        order_id: 'order_rzp_1',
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
    let verified = false
    vi.mocked(createOrder).mockResolvedValueOnce(createdOrder)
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
        razorpay_order_id: 'order_rzp_1',
        razorpay_payment_id: 'pay_rzp_1',
        razorpay_signature: 'sig_1',
      })
    })

    renderCartPage()
    expect(await screen.findByText('Veg Bowl')).toBeInTheDocument()

    const payButton = screen.getByRole('button', { name: 'Continue to payment' })
    expect(payButton).toBeDisabled()

    await user.click(screen.getByRole('radio', { name: 'Outside Campus' }))
    expect(payButton).toBeDisabled()
    const outsideInput = screen.getByLabelText(
      'Where outside campus should the restaurant meet you?',
    )
    fireEvent.change(outsideInput, { target: { value: '   ' } })
    expect(payButton).toBeDisabled()

    await user.click(screen.getByRole('radio', { name: 'Campus' }))
    expect(screen.getByText('Campus pickup point: Main Gate')).toBeInTheDocument()
    expect(payButton).toBeEnabled()

    await user.click(payButton)

    await waitFor(() => {
      expect(createOrder).toHaveBeenCalledWith(
        {
          restaurant_slug: 'campus-cafe',
          items: [{ menu_item_id: 'item-1', quantity: 1 }],
          order_location_type: 'campus',
          customer_location: 'Main Gate',
        },
        'idem-key-1',
      )
    })
    expect(loadRazorpayCheckout).toHaveBeenCalled()
    expect(await screen.findByText('Payment verified')).toBeInTheDocument()
    expect(useCartStore.getState().items).toEqual([])
    expect(useCartStore.getState().addItem('campus-cafe', 'item-1')).toBe('added')
    expect(useCartStore.getState().checkout.orderId).toBeNull()
  })

  it('hydrates persisted location, keeps controls unlocked after lost order responses, and reuses idempotency key when unmodified', async () => {
    const user = userEvent.setup()
    localStorage.setItem(
      'bitelane-customer-cart',
      JSON.stringify({
        state: {
          restaurantSlug: 'campus-cafe',
          items: [{ menuItemId: 'item-1', quantity: 1 }],
          checkout: {
            ownerId: 'customer-1',
            orderLocationType: 'outside',
            customerLocation: 'Opposite East Gate, College Road',
            orderIdempotencyKey: null,
            orderId: null,
            orderNumber: null,
            paymentIdempotencyKey: null,
            paymentId: null,
          },
        },
        version: 3,
      }),
    )
    await useCartStore.persist.rehydrate()

    vi.mocked(createOrder)
      .mockRejectedValueOnce(new Error('Network response lost'))
      .mockResolvedValueOnce({
        id: 'order-replayed',
        order_number: 'BL-REPLAY',
        restaurant: { name: 'Campus Cafe', slug: 'campus-cafe' },
        subtotal: '80.00',
        commission_amount: '4.00',
        restaurant_amount: '76.00',
        total_amount: '80.00',
        order_status: 'pending_acceptance',
        payment_status: 'pending',
        order_location_type: 'outside',
        customer_location: 'Opposite East Gate, College Road',
        special_instructions: null,
        created_at: '2026-12-05T10:00:00Z',
        updated_at: '2026-12-05T10:00:00Z',
        items: [],
      })
    const retryAttempt: PaymentAttempt = {
      id: 'pay-retry',
      order_id: 'order-replayed',
      attempt_status: 'pending',
      order_status: 'pending_acceptance',
      order_payment_status: 'pending',
      amount: '80.00',
      currency: 'INR',
      expires_at: '2026-12-05T10:10:00Z',
      checkout: null,
      requires_reconciliation: false,
      message: null,
    }
    vi.mocked(startPaymentAttempt).mockResolvedValueOnce(retryAttempt)
    vi.mocked(fetchPaymentAttempt).mockResolvedValue(retryAttempt)

    renderCartPage()
    expect(await screen.findByText('Veg Bowl')).toBeInTheDocument()
    const outsideInput = screen.getByLabelText(
      'Where outside campus should the restaurant meet you?',
    )
    expect(outsideInput).toHaveValue('Opposite East Gate, College Road')

    await user.click(screen.getByRole('button', { name: 'Continue to payment' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Network response lost')

    // Controls and pickup location remain completely unlocked even after an order attempt started.
    expect(screen.queryByText('Locked for this order')).not.toBeInTheDocument()
    expect(
      screen.queryByText('Cart items are locked while an order request or payment is in progress.'),
    ).not.toBeInTheDocument()
    expect(screen.getByRole('radiogroup', { name: 'Pickup location type' })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'Campus' })).toBeEnabled()
    expect(screen.getByRole('radio', { name: 'Outside Campus' })).toBeEnabled()
    expect(outsideInput).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Clear cart' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Remove' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Increase quantity of Veg Bowl' })).toBeEnabled()

    // Retrying without changing cart or location reuses the same idempotency key.
    await user.click(screen.getByRole('button', { name: 'Continue to payment' }))
    await waitFor(() => {
      expect(createOrder).toHaveBeenCalledTimes(2)
    })
    expect(createOrder).toHaveBeenNthCalledWith(
      2,
      {
        restaurant_slug: 'campus-cafe',
        items: [{ menu_item_id: 'item-1', quantity: 1 }],
        order_location_type: 'outside',
        customer_location: 'Opposite East Gate, College Road',
      },
      'idem-key-1',
    )
    expect(screen.queryByText('Locked for this order')).not.toBeInTheDocument()
    expect(fetchOrder).not.toHaveBeenCalled()
  })

  it('keeps cart and pickup location editable when an earlier order/payment attempt exists and places a separate order after edits', async () => {
    const user = userEvent.setup()
    useCartStore.setState({
      restaurantSlug: 'campus-cafe',
      items: [
        { menuItemId: 'item-1', quantity: 2 },
        { menuItemId: 'item-2', quantity: 1 },
      ],
      checkout: {
        ownerId: 'customer-1',
        orderLocationType: 'campus',
        customerLocation: 'Library Courtyard',
        specialInstructions: '',
        orderIdempotencyKey: 'existing-order-key',
        orderId: 'order-existing',
        orderNumber: 'BL-EXISTING',
        paymentIdempotencyKey: 'pay-existing-key',
        paymentId: 'pay-existing',
      },
      previousOrder: null,
    })
    const failedAttempt: PaymentAttempt = {
      id: 'pay-existing',
      order_id: 'order-existing',
      attempt_status: 'failed',
      order_status: 'pending_acceptance',
      order_payment_status: 'failed',
      amount: '180.00',
      currency: 'INR',
      expires_at: '2026-12-05T10:10:00Z',
      checkout: null,
      requires_reconciliation: false,
      message: 'Payment failed',
    }
    const checkoutAttempt: PaymentAttempt = {
      id: 'pay-new',
      order_id: 'order-existing',
      attempt_status: 'pending',
      order_status: 'pending_acceptance',
      order_payment_status: 'pending',
      amount: '180.00',
      currency: 'INR',
      expires_at: '2026-12-05T10:10:00Z',
      checkout: {
        key: 'rzp_test_key',
        order_id: 'order_rzp_existing',
        amount: 18000,
        currency: 'INR',
      },
      requires_reconciliation: false,
      message: null,
    }
    const replacementOrder: CustomerOrder = {
      id: 'order-replacement',
      order_number: 'BL-REPLACE',
      restaurant: { name: 'Campus Cafe', slug: 'campus-cafe' },
      subtotal: '240.00',
      commission_amount: '12.00',
      restaurant_amount: '228.00',
      total_amount: '240.00',
      order_status: 'pending_acceptance',
      payment_status: 'pending',
      order_location_type: 'outside',
      customer_location: 'Opposite East Gate',
      special_instructions: 'Ring on arrival',
      created_at: '2026-12-05T10:02:00Z',
      updated_at: '2026-12-05T10:02:00Z',
      items: [],
    }
    const replacementAttempt: PaymentAttempt = {
      id: 'pay-replacement',
      order_id: 'order-replacement',
      attempt_status: 'pending',
      order_status: 'pending_acceptance',
      order_payment_status: 'pending',
      amount: '240.00',
      currency: 'INR',
      expires_at: '2026-12-05T10:12:00Z',
      checkout: {
        key: 'rzp_test_key',
        order_id: 'order_rzp_replace',
        amount: 24000,
        currency: 'INR',
      },
      requires_reconciliation: false,
      message: null,
    }
    const replacementSuccess: PaymentAttempt = {
      ...replacementAttempt,
      attempt_status: 'success',
      order_payment_status: 'success',
    }
    vi.mocked(fetchPaymentAttempt).mockImplementation(async (orderId) =>
      orderId === 'order-replacement' ? replacementSuccess : failedAttempt,
    )
    vi.mocked(startPaymentAttempt)
      .mockResolvedValueOnce(checkoutAttempt)
      .mockResolvedValueOnce(replacementAttempt)
    vi.mocked(verifyPaymentAttempt)
      .mockRejectedValueOnce(new Error('Network error verifying payment'))
      .mockResolvedValueOnce(replacementSuccess)
    vi.mocked(createOrder).mockResolvedValueOnce(replacementOrder)
    vi.mocked(openRazorpayCheckout)
      .mockImplementationOnce((options) => {
        options.handler({
          razorpay_order_id: 'order_rzp_existing',
          razorpay_payment_id: 'pay_rzp_uncertain',
          razorpay_signature: 'sig_uncertain',
        })
      })
      .mockImplementationOnce((options) => {
        options.handler({
          razorpay_order_id: 'order_rzp_replace',
          razorpay_payment_id: 'pay_rzp_replace',
          razorpay_signature: 'sig_replace',
        })
      })

    renderCartPage()
    expect(await screen.findByText('Veg Bowl')).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'Campus' })).toBeEnabled()
    expect(screen.getByText('Campus pickup point: Main Gate')).toBeInTheDocument()
    expect(within(screen.getByTestId('campus-location-panel')).queryByRole('textbox')).not.toBeInTheDocument()
    expect(screen.queryByText('Locked for this order')).not.toBeInTheDocument()
    expect(
      screen.queryByText('Cart items are locked while an order request or payment is in progress.'),
    ).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Clear cart' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Increase quantity of Veg Bowl' })).toBeEnabled()

    // Retrying unmodified still resumes existing order without calling createOrder.
    await user.click(screen.getByRole('button', { name: 'Continue secure checkout' }))
    await waitFor(() => {
      expect(startPaymentAttempt).toHaveBeenCalledWith('order-existing', 'idem-key-1')
    })
    expect(createOrder).not.toHaveBeenCalled()
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Network error verifying payment',
    )

    // Now edit items, remove an item, switch Campus -> Outside Campus, and edit location & notes.
    await user.click(screen.getByRole('button', { name: 'Increase quantity of Veg Bowl' }))
    const removeButtons = screen.getAllByRole('button', { name: 'Remove' })
    await user.click(removeButtons[1])
    expect(useCartStore.getState().items).toEqual([{ menuItemId: 'item-1', quantity: 3 }])

    await user.click(screen.getByRole('radio', { name: 'Outside Campus' }))
    fireEvent.change(
      screen.getByLabelText('Where outside campus should the restaurant meet you?'),
      { target: { value: 'Opposite East Gate' } },
    )
    fireEvent.change(screen.getByLabelText('Special instructions (optional)'), {
      target: { value: 'Ring on arrival' },
    })

    // Previous order snapshot notice appears, old payment attempt is detached, button returns to Continue to payment.
    expect(
      screen.getByText(/Your cart or pickup details changed after order BL-EXISTING was created\./),
    ).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'View earlier order' })).toHaveAttribute(
      'href',
      '/orders/order-existing',
    )
    expect(useCartStore.getState().checkout.orderId).toBeNull()
    expect(useCartStore.getState().checkout.paymentId).toBeNull()

    await user.click(screen.getByRole('button', { name: 'Continue to payment' }))
    await waitFor(() => {
      expect(createOrder).toHaveBeenCalledWith(
        {
          restaurant_slug: 'campus-cafe',
          items: [{ menu_item_id: 'item-1', quantity: 3 }],
          order_location_type: 'outside',
          customer_location: 'Opposite East Gate',
          special_instructions: 'Ring on arrival',
        },
        'idem-key-2',
      )
    })
    await waitFor(() => {
      expect(startPaymentAttempt).toHaveBeenNthCalledWith(2, 'order-replacement', 'idem-key-3')
    })
    expect(await screen.findByText('Payment verified')).toBeInTheDocument()
  })

  it('blocks checkout for incomplete profiles without auto-filling per-order pickup location', async () => {
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce({
      ...completeCustomerProfile,
      phone: null,
      default_location_type: null,
      default_location: null,
      profile_completed: false,
      profile_completed_at: null,
    })

    renderCartPage(customerSession)

    expect(
      await screen.findByText('Complete your profile before ordering'),
    ).toBeInTheDocument()
    const completeLink = screen.getByRole('link', { name: 'Complete profile' })
    expect(completeLink).toHaveAttribute('href', '/complete-profile')
    expect(
      screen.getByRole('button', { name: 'Continue to payment' }),
    ).toBeDisabled()

    // Even for complete profiles, saved default location does not auto-populate per-order pickup location.
    cleanup()
    vi.mocked(fetchCurrentProfile).mockResolvedValueOnce(completeCustomerProfile)
    renderCartPage(customerSession)
    await screen.findByText('Veg Bowl')
    expect(
      screen.getByText('Select Campus or Outside Campus to enter your pickup location.'),
    ).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: 'Continue to payment' }),
    ).toBeDisabled()
  })

  it('submits trimmed special instructions with Outside Campus checkout and keeps fields editable', async () => {
    const user = userEvent.setup()
    const createdOrder: CustomerOrder = {
      id: 'order-outside-1',
      order_number: 'BL-OUT1',
      restaurant: { name: 'Campus Cafe', slug: 'campus-cafe' },
      subtotal: '80.00',
      commission_amount: '4.00',
      restaurant_amount: '76.00',
      total_amount: '80.00',
      order_status: 'pending_acceptance',
      payment_status: 'pending',
      order_location_type: 'outside',
      customer_location: 'Near North Gate Bus Stand',
      special_instructions: 'Extra tissue and less spicy',
      created_at: '2026-12-05T10:00:00Z',
      updated_at: '2026-12-05T10:00:00Z',
      items: [],
    }
    vi.mocked(createOrder).mockResolvedValueOnce(createdOrder)
    vi.mocked(startPaymentAttempt).mockRejectedValueOnce(
      new Error('Payment attempt paused'),
    )

    renderCartPage(customerSession)
    await screen.findByText('Veg Bowl')

    await user.click(screen.getByRole('radio', { name: 'Outside Campus' }))
    fireEvent.change(
      screen.getByLabelText('Where outside campus should the restaurant meet you?'),
      { target: { value: '  Near North Gate Bus Stand  ' } },
    )
    fireEvent.change(screen.getByLabelText('Special instructions (optional)'), {
      target: { value: '  Extra tissue and less spicy  ' },
    })

    await user.click(screen.getByRole('button', { name: 'Continue to payment' }))

    await waitFor(() => {
      expect(createOrder).toHaveBeenCalledWith(
        {
          restaurant_slug: 'campus-cafe',
          items: [{ menu_item_id: 'item-1', quantity: 1 }],
          order_location_type: 'outside',
          customer_location: 'Near North Gate Bus Stand',
          special_instructions: 'Extra tissue and less spicy',
        },
        'idem-key-1',
      )
    })
    expect(screen.queryByText('Locked for this order')).not.toBeInTheDocument()
    expect(screen.getByLabelText('Special instructions (optional)')).toBeEnabled()
  })

  it('aborts attaching stale order/payment IDs when cart changes while createOrder is pending', async () => {
    const user = userEvent.setup()
    let resolveOrder!: (order: CustomerOrder) => void
    vi.mocked(createOrder).mockImplementationOnce(
      () =>
        new Promise<CustomerOrder>((resolve) => {
          resolveOrder = resolve
        }),
    )

    renderCartPage(customerSession)
    await screen.findByText('Veg Bowl')
    await user.click(screen.getByRole('radio', { name: 'Campus' }))
    expect(screen.getByText('Campus pickup point: Main Gate')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Continue to payment' }))
    await waitFor(() => {
      expect(createOrder).toHaveBeenCalledTimes(1)
    })

    // Customer edits quantity while createOrder is still in flight.
    await user.click(screen.getByRole('button', { name: 'Increase quantity of Veg Bowl' }))
    expect(useCartStore.getState().items).toEqual([{ menuItemId: 'item-1', quantity: 2 }])

    resolveOrder({
      id: 'order-inflight',
      order_number: 'BL-INFLIGHT',
      restaurant: { name: 'Campus Cafe', slug: 'campus-cafe' },
      subtotal: '80.00',
      commission_amount: '4.00',
      restaurant_amount: '76.00',
      total_amount: '80.00',
      order_status: 'pending_acceptance',
      payment_status: 'pending',
      order_location_type: 'campus',
      customer_location: 'Main Gate',
      special_instructions: null,
      created_at: '2026-12-05T10:00:00Z',
      updated_at: '2026-12-05T10:00:00Z',
      items: [],
    })

    expect(
      await screen.findByText(/Order BL-INFLIGHT was created before your cart changes\./),
    ).toBeInTheDocument()
    expect(useCartStore.getState().checkout.orderId).toBeNull()
    expect(useCartStore.getState().checkout.orderIdempotencyKey).toBeNull()
    expect(useCartStore.getState().checkout.paymentId).toBeNull()
    expect(useCartStore.getState().previousOrder?.orderId).toBe('order-inflight')
    expect(startPaymentAttempt).not.toHaveBeenCalled()
    expect(openRazorpayCheckout).not.toHaveBeenCalled()
  })

  it('does not persist returned paymentId or open Razorpay when cart changes while startPaymentAttempt is pending', async () => {
    const user = userEvent.setup()
    useCartStore.setState({
      restaurantSlug: 'campus-cafe',
      items: [{ menuItemId: 'item-1', quantity: 1 }],
      checkout: {
        ownerId: 'customer-1',
        orderLocationType: 'campus',
        customerLocation: 'Library Courtyard',
        specialInstructions: '',
        orderIdempotencyKey: 'order-key-start-race',
        orderId: 'order-start-race',
        orderNumber: 'BL-STARTRACE',
        paymentIdempotencyKey: null,
        paymentId: null,
      },
      previousOrder: null,
    })

    let resolveAttempt!: (attempt: PaymentAttempt) => void
    vi.mocked(startPaymentAttempt).mockImplementationOnce(
      () =>
        new Promise<PaymentAttempt>((resolve) => {
          resolveAttempt = resolve
        }),
    )

    renderCartPage(customerSession)
    await screen.findByText('Veg Bowl')
    await user.click(screen.getByRole('button', { name: 'Continue secure checkout' }))
    await waitFor(() => {
      expect(startPaymentAttempt).toHaveBeenCalledWith('order-start-race', 'idem-key-1')
    })

    // Customer toggles quantity 1 -> 2 -> 1 while startPaymentAttempt is awaiting.
    await user.click(screen.getByRole('button', { name: 'Increase quantity of Veg Bowl' }))
    await user.click(screen.getByRole('button', { name: 'Decrease quantity of Veg Bowl' }))

    resolveAttempt({
      id: 'pay-stale-response',
      order_id: 'order-start-race',
      attempt_status: 'pending',
      order_status: 'pending_acceptance',
      order_payment_status: 'pending',
      amount: '80.00',
      currency: 'INR',
      expires_at: '2026-12-05T10:10:00Z',
      checkout: {
        key: 'rzp_test_key',
        order_id: 'order_rzp_stale',
        amount: 8000,
        currency: 'INR',
      },
      requires_reconciliation: false,
      message: null,
    })

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Continue to payment' })).toBeEnabled()
    })
    expect(useCartStore.getState().checkout.paymentId).toBeNull()
    expect(useCartStore.getState().checkout.paymentIdempotencyKey).toBeNull()
    expect(useCartStore.getState().checkout.orderId).toBeNull()
    expect(useCartStore.getState().previousOrder?.orderId).toBe('order-start-race')
    expect(loadRazorpayCheckout).not.toHaveBeenCalled()
    expect(openRazorpayCheckout).not.toHaveBeenCalled()
  })

  it('ignores stale fetchPaymentAttempt result without wiping edited pickup details or calling startPaymentAttempt', async () => {
    const user = userEvent.setup()
    useCartStore.setState({
      restaurantSlug: 'campus-cafe',
      items: [{ menuItemId: 'item-1', quantity: 1 }],
      checkout: {
        ownerId: 'customer-1',
        orderLocationType: 'campus',
        customerLocation: 'Hostel 4',
        specialInstructions: '',
        orderIdempotencyKey: 'order-key-fetch-race',
        orderId: 'order-fetch-race',
        orderNumber: 'BL-FETCHRACE',
        paymentIdempotencyKey: 'pay-key-old',
        paymentId: 'pay-old',
      },
      previousOrder: null,
    })

    let resolveFetch!: (attempt: PaymentAttempt) => void
    vi.mocked(fetchPaymentAttempt)
      .mockResolvedValueOnce({
        id: 'pay-old',
        order_id: 'order-fetch-race',
        attempt_status: 'pending',
        order_status: 'pending_acceptance',
        order_payment_status: 'pending',
        amount: '80.00',
        currency: 'INR',
        expires_at: '2026-12-05T10:10:00Z',
        checkout: null,
        requires_reconciliation: false,
        message: null,
      })
      .mockImplementationOnce(
        () =>
          new Promise<PaymentAttempt>((resolve) => {
            resolveFetch = resolve
          }),
      )

    renderCartPage(customerSession)
    await screen.findByText('Veg Bowl')
    await screen.findByText('Payment status: pending.')
    await user.click(screen.getByRole('button', { name: 'Continue secure checkout' }))
    await waitFor(() => {
      expect(fetchPaymentAttempt).toHaveBeenCalledTimes(2)
    })

    // Switch pickup location while fetchPaymentAttempt is pending.
    await user.click(screen.getByRole('radio', { name: 'Outside Campus' }))
    fireEvent.change(
      screen.getByLabelText('Where outside campus should the restaurant meet you?'),
      { target: { value: 'New East Gate' } },
    )

    // Even if old attempt was expired or failed, it must not clear edited location or start a payment.
    resolveFetch({
      id: 'pay-old',
      order_id: 'order-fetch-race',
      attempt_status: 'expired',
      order_status: 'expired',
      order_payment_status: 'failed',
      amount: '80.00',
      currency: 'INR',
      expires_at: '2026-12-05T09:00:00Z',
      checkout: null,
      requires_reconciliation: false,
      message: 'Expired',
    })

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Continue to payment' })).toBeEnabled()
    })
    expect(useCartStore.getState().checkout.orderLocationType).toBe('outside')
    expect(useCartStore.getState().checkout.customerLocation).toBe('New East Gate')
    expect(useCartStore.getState().checkout.orderId).toBeNull()
    expect(startPaymentAttempt).not.toHaveBeenCalled()
    expect(openRazorpayCheckout).not.toHaveBeenCalled()
  })

  it('prevents Razorpay Checkout from opening if cart is edited while loadRazorpayCheckout resolves', async () => {
    const user = userEvent.setup()
    useCartStore.setState({
      restaurantSlug: 'campus-cafe',
      items: [{ menuItemId: 'item-1', quantity: 1 }],
      checkout: {
        ownerId: 'customer-1',
        orderLocationType: 'campus',
        customerLocation: 'Library Courtyard',
        specialInstructions: '',
        orderIdempotencyKey: 'order-key-rzp-race',
        orderId: 'order-rzp-race',
        orderNumber: 'BL-RZPRACE',
        paymentIdempotencyKey: null,
        paymentId: null,
      },
      previousOrder: null,
    })

    const rzpRaceAttempt: PaymentAttempt = {
      id: 'pay-rzp-race',
      order_id: 'order-rzp-race',
      attempt_status: 'pending',
      order_status: 'pending_acceptance',
      order_payment_status: 'pending',
      amount: '80.00',
      currency: 'INR',
      expires_at: '2026-12-05T10:10:00Z',
      checkout: {
        key: 'rzp_test_key',
        order_id: 'order_provider_race',
        amount: 8000,
        currency: 'INR',
      },
      requires_reconciliation: false,
      message: null,
    }
    vi.mocked(fetchPaymentAttempt).mockResolvedValue(rzpRaceAttempt)
    vi.mocked(startPaymentAttempt).mockResolvedValueOnce(rzpRaceAttempt)

    let resolveSdk!: () => void
    vi.mocked(loadRazorpayCheckout).mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          resolveSdk = resolve
        }),
    )

    renderCartPage(customerSession)
    await screen.findByText('Veg Bowl')
    await user.click(screen.getByRole('button', { name: 'Continue secure checkout' }))
    await waitFor(() => {
      expect(loadRazorpayCheckout).toHaveBeenCalledTimes(1)
    })

    // Edit special instructions while checkout script is loading.
    fireEvent.change(screen.getByLabelText('Special instructions (optional)'), {
      target: { value: 'Call at gate' },
    })

    resolveSdk()
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Continue to payment' })).toBeEnabled()
    })
    expect(openRazorpayCheckout).not.toHaveBeenCalled()
    expect(useCartStore.getState().checkout.paymentId).toBeNull()
  })
})
