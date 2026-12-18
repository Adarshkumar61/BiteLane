import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@supabase/supabase-js'
import { AuthContext, type AuthContextValue } from '@/auth/AuthContext'
import { CustomerOrdersPage } from '@/pages/CustomerOrdersPage'
import {
  fetchMyOrderPickupCode,
  fetchMyOrders,
  fetchOrder,
  fetchPushStatus,
} from '@/lib/api'
import type { CustomerOrder } from '@/types'

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    fetchMyOrders: vi.fn(),
    fetchOrder: vi.fn(),
    fetchMyOrderPickupCode: vi.fn(),
    fetchPushStatus: vi.fn(),
  }
})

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

function makeOrder(overrides: Partial<CustomerOrder> = {}): CustomerOrder {
  return {
    id: 'order-1',
    order_number: 'BL-101',
    restaurant: {
      name: 'Campus Cafe',
      slug: 'campus-cafe',
    },
    subtotal: '120.00',
    commission_amount: '6.00',
    restaurant_amount: '114.00',
    total_amount: '120.00',
    order_status: 'preparing',
    payment_status: 'success',
    order_location_type: 'campus',
    customer_location: 'Hostel H1, Room 204',
    special_instructions: 'No onions',
    created_at: '2026-12-05T10:00:00.000Z',
    updated_at: '2026-12-05T10:05:00.000Z',
    items: [
      {
        menu_item_id: 'item-1',
        item_name: 'Veg Bowl',
        unit_price: '60.00',
        quantity: 2,
        line_total: '120.00',
      },
    ],
    refund: null,
    pickup_code: null,
    pickup_code_expires_at: null,
    pickup_code_redeemed_at: null,
    ...overrides,
  }
}

function renderCustomerOrdersPage(initialPath = '/orders') {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const authValue: AuthContextValue = {
    session: customerSession,
    loading: false,
    isConfigured: true,
    initializationError: null,
    signInWithGoogle: vi.fn(),
    signOut: vi.fn(),
  }
  return render(
    <QueryClientProvider client={queryClient}>
      <AuthContext.Provider value={authValue}>
        <MemoryRouter initialEntries={[initialPath]}>
          <Routes>
            <Route path="/orders" element={<CustomerOrdersPage />} />
            <Route path="/orders/:orderId" element={<CustomerOrdersPage />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

describe('CustomerOrdersPage tracking and pickup code experience', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    vi.mocked(fetchPushStatus).mockResolvedValue({
      push_configured: false,
      vapid_public_key: null,
      active_subscription_count: 0,
    })
  })

  afterEach(() => {
    cleanup()
  })

  it('shows accessible reduced-motion skeleton loading then empty state when no orders exist', async () => {
    vi.mocked(fetchMyOrders).mockResolvedValue([])
    renderCustomerOrdersPage()

    const status = screen.getByRole('status')
    expect(status).toHaveAttribute('aria-busy', 'true')
    expect(status).toHaveTextContent('Loading your orders…')
    expect(status.querySelector('.motion-reduce\\:animate-none')).not.toBeNull()
    expect(
      await screen.findByText('You have not placed any orders yet.'),
    ).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Browse restaurants' })).toHaveAttribute(
      'href',
      '/#restaurants',
    )
  })

  it('shows error state and retries loading customer orders', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchMyOrders)
      .mockRejectedValueOnce(new Error('Network offline'))
      .mockResolvedValueOnce([])

    renderCustomerOrdersPage()

    expect(await screen.findByRole('alert')).toHaveTextContent('Network offline')
    await user.click(screen.getByRole('button', { name: 'Retry' }))

    expect(
      await screen.findByText('You have not placed any orders yet.'),
    ).toBeInTheDocument()
  })

  it('renders order details, CAMPUS/OUTSIDE location, and retrieves active 4-digit pickup code on ready_for_pickup', async () => {
    const user = userEvent.setup()
    const preparingOrder = makeOrder()
    const readyOrder = makeOrder({
      id: 'order-2',
      order_number: 'BL-102',
      order_status: 'ready_for_pickup',
      order_location_type: 'outside',
      customer_location: 'Opposite East Gate',
      pickup_code: null,
      pickup_code_expires_at: '2026-12-20T10:00:00.000Z',
    })

    vi.mocked(fetchMyOrders).mockResolvedValue([preparingOrder, readyOrder])
    vi.mocked(fetchOrder).mockImplementation(async (orderId) =>
      orderId === 'order-2' ? readyOrder : preparingOrder,
    )
    vi.mocked(fetchMyOrderPickupCode).mockResolvedValue({
      order_id: 'order-2',
      order_number: 'BL-102',
      order_status: 'ready_for_pickup',
      pickup_code: '4821',
      expires_at: '2099-12-20T10:00:00.000Z',
      redeemed_at: null,
    })

    renderCustomerOrdersPage()

    expect(
      await screen.findByText(/Your four-digit pickup code will appear here/),
    ).toBeInTheDocument()
    expect(screen.getByText('Campus pickup')).toBeInTheDocument()
    expect(screen.getByText('Hostel H1, Room 204')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /BL-102/i }))

    expect(
      await screen.findByLabelText('Four-digit pickup code'),
    ).toHaveTextContent('4821')
    expect(screen.getByText('Outside Campus pickup')).toBeInTheDocument()
    expect(screen.getByText('Opposite East Gate')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Refresh code' }))
    await waitFor(() => {
      expect(fetchMyOrderPickupCode).toHaveBeenCalledWith(
        'order-2',
        expect.objectContaining({ signal: expect.any(AbortSignal) }),
      )
    })
  })

  it('aborts in-flight pickup code refresh when user switches orders', async () => {
    const user = userEvent.setup()
    const readyOrderOne = makeOrder({
      id: 'order-1',
      order_number: 'BL-101',
      order_status: 'ready_for_pickup',
      pickup_code: '1111',
      pickup_code_expires_at: '2099-12-20T10:00:00.000Z',
    })
    const secondOrder = makeOrder({
      id: 'order-2',
      order_number: 'BL-102',
      order_status: 'preparing',
      pickup_code: null,
    })

    let capturedSignal: AbortSignal | undefined
    vi.mocked(fetchMyOrders).mockResolvedValue([readyOrderOne, secondOrder])
    vi.mocked(fetchOrder).mockImplementation(async (orderId) =>
      orderId === 'order-2' ? secondOrder : readyOrderOne,
    )
    vi.mocked(fetchMyOrderPickupCode).mockImplementation(
      (_orderId, options) =>
        new Promise((_resolve, reject) => {
          capturedSignal = options?.signal
          options?.signal?.addEventListener('abort', () => {
            reject(new DOMException('Aborted', 'AbortError'))
          })
        }),
    )

    renderCustomerOrdersPage()

    expect(
      await screen.findByLabelText('Four-digit pickup code'),
    ).toHaveTextContent('1111')

    await user.click(screen.getByRole('button', { name: 'Refresh code' }))
    expect(capturedSignal?.aborted).toBe(false)

    await user.click(screen.getByRole('button', { name: /BL-102/i }))

    await waitFor(() => {
      expect(capturedSignal?.aborted).toBe(true)
    })
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('shows disabled notice until restaurant reissues replacement pickup code', async () => {
    const user = userEvent.setup()
    const disabledOrder = makeOrder({
      order_status: 'ready_for_pickup',
      pickup_code: null,
      pickup_code_disabled: true,
      pickup_code_expires_at: '2099-12-20T10:00:00.000Z',
    })
    vi.mocked(fetchMyOrders).mockResolvedValue([disabledOrder])
    vi.mocked(fetchOrder).mockResolvedValue(disabledOrder)
    vi.mocked(fetchMyOrderPickupCode)
      .mockResolvedValueOnce({
        order_id: 'order-1',
        order_number: 'BL-101',
        order_status: 'ready_for_pickup',
        pickup_code: null,
        expires_at: '2099-12-20T10:00:00.000Z',
        redeemed_at: null,
        disabled: true,
        reissued_at: null,
      })
      .mockResolvedValueOnce({
        order_id: 'order-1',
        order_number: 'BL-101',
        order_status: 'ready_for_pickup',
        pickup_code: '9054',
        expires_at: '2099-12-21T10:00:00.000Z',
        redeemed_at: null,
        disabled: false,
        reissued_at: '2026-12-05T12:00:00.000Z',
      })

    renderCustomerOrdersPage()

    expect(await screen.findByRole('alert')).toHaveTextContent(
      /disabled after too many incorrect verification attempts/i,
    )
    expect(screen.queryByLabelText('Four-digit pickup code')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Refresh code' }))

    expect(
      await screen.findByLabelText('Four-digit pickup code'),
    ).toHaveTextContent('9054')
    expect(screen.getByText(/Replacement code issued/)).toBeInTheDocument()
  })

  it('shows expired pickup code notice when active code window has passed', async () => {
    const expiredReadyOrder = makeOrder({
      order_status: 'ready_for_pickup',
      pickup_code: null,
      pickup_code_expires_at: '2020-01-01T10:00:00.000Z',
    })
    vi.mocked(fetchMyOrders).mockResolvedValue([expiredReadyOrder])
    vi.mocked(fetchOrder).mockResolvedValue(expiredReadyOrder)
    vi.mocked(fetchMyOrderPickupCode).mockResolvedValue({
      order_id: 'order-1',
      order_number: 'BL-101',
      order_status: 'ready_for_pickup',
      pickup_code: null,
      expires_at: '2020-01-01T10:00:00.000Z',
      redeemed_at: null,
    })

    renderCustomerOrdersPage()

    expect(await screen.findByRole('alert')).toHaveTextContent(
      /This pickup code expired on/,
    )
    expect(screen.queryByLabelText('Four-digit pickup code')).not.toBeInTheDocument()
  })

  it('shows completed banner with redemption time and hides pickup code when completed', async () => {
    const completedOrder = makeOrder({
      order_status: 'completed',
      pickup_code: null,
      pickup_code_redeemed_at: '2026-12-05T11:30:00.000Z',
    })
    vi.mocked(fetchMyOrders).mockResolvedValue([completedOrder])
    vi.mocked(fetchOrder).mockResolvedValue(completedOrder)

    renderCustomerOrdersPage('/orders/order-1')

    expect(await screen.findByText('Order completed')).toBeInTheDocument()
    expect(screen.getByText(/Pickup verified on/)).toBeInTheDocument()
    expect(fetchMyOrderPickupCode).not.toHaveBeenCalled()
  })

  it('shows neutral completion banner without claiming OTP verification when completed without redemption timestamp', async () => {
    const completedBypassOrder = makeOrder({
      order_status: 'completed',
      pickup_code: null,
      pickup_code_redeemed_at: null,
    })
    vi.mocked(fetchMyOrders).mockResolvedValue([completedBypassOrder])
    vi.mocked(fetchOrder).mockResolvedValue(completedBypassOrder)

    renderCustomerOrdersPage('/orders/order-1')

    expect(await screen.findByText('Order completed')).toBeInTheDocument()
    expect(
      screen.getByText('Your pickup order has been completed.'),
    ).toBeInTheDocument()
    expect(fetchMyOrderPickupCode).not.toHaveBeenCalled()
  })

  it('shows paid confirmation deadline and automatic cancellation plus refund states accurately', async () => {
    const pendingPaidOrder = makeOrder({
      order_status: 'pending_acceptance',
      payment_status: 'success',
      paid_at: '2026-12-05T10:00:00.000Z',
      acceptance_deadline_at: '2099-12-05T10:05:00.000Z',
    })
    const cancelledPendingRefund = makeOrder({
      id: 'order-2',
      order_number: 'BL-102',
      order_status: 'cancelled',
      payment_status: 'success',
      cancellation_reason:
        'Order automatically cancelled because the restaurant did not accept within the time limit.',
      refund: {
        status: 'pending',
        source: 'auto_cancel_timeout',
        amount: '120.00',
        currency: 'INR',
        reason: 'Timeout cancellation refund',
        created_at: '2026-12-05T10:05:00.000Z',
        processed_at: null,
      },
    })
    const cancelledReconciliation = makeOrder({
      id: 'order-3',
      order_number: 'BL-103',
      order_status: 'cancelled',
      payment_status: 'reconciliation_required',
      refund: {
        status: 'reconciliation_required',
        source: 'auto_cancel_timeout',
        amount: '120.00',
        currency: 'INR',
        reason: 'Timeout cancellation refund',
        created_at: '2026-12-05T10:05:00.000Z',
        processed_at: null,
      },
    })

    vi.mocked(fetchMyOrders).mockResolvedValue([pendingPaidOrder])
    vi.mocked(fetchOrder).mockResolvedValue(pendingPaidOrder)

    renderCustomerOrdersPage()

    expect(
      await screen.findByText(/Payment confirmed · Waiting for restaurant acceptance/),
    ).toBeInTheDocument()
    expect(screen.getByText(/Confirm by/)).toBeInTheDocument()

    cleanup()

    vi.mocked(fetchMyOrders).mockResolvedValue([cancelledPendingRefund])
    vi.mocked(fetchOrder).mockResolvedValue(cancelledPendingRefund)
    renderCustomerOrdersPage('/orders/order-2')

    expect(await screen.findByText('Order cancelled')).toBeInTheDocument()
    expect(
      screen.getByText(/Refund processing: ₹120\.00/),
    ).toBeInTheDocument()

    cleanup()

    vi.mocked(fetchMyOrders).mockResolvedValue([cancelledReconciliation])
    vi.mocked(fetchOrder).mockResolvedValue(cancelledReconciliation)
    renderCustomerOrdersPage('/orders/order-3')

    expect(
      await screen.findByText(/Refund needs support review: ₹120\.00/),
    ).toBeInTheDocument()
    expect(screen.getByText(/Share order BL-103/)).toBeInTheDocument()
  })

  it('does not request or show pickup OTP for ₹49 or below ready orders, while showing OTP for ₹50+ orders', async () => {
    const lowValueReady = makeOrder({
      id: 'order-49',
      order_number: 'BL-049',
      total_amount: '49.00',
      subtotal: '49.00',
      commission_amount: '2.45',
      restaurant_amount: '46.55',
      pickup_otp_required: false,
      order_status: 'ready_for_pickup',
      pickup_code: null,
      pickup_code_expires_at: null,
    })
    vi.mocked(fetchMyOrders).mockResolvedValue([lowValueReady])
    vi.mocked(fetchOrder).mockResolvedValue(lowValueReady)

    renderCustomerOrdersPage('/orders/order-49')

    expect(
      await screen.findByTestId('customer-pickup-ready-no-otp'),
    ).toHaveTextContent('No pickup OTP is required for orders of ₹49 or below.')
    expect(screen.queryByTestId('customer-pickup-code-card')).not.toBeInTheDocument()
    expect(fetchMyOrderPickupCode).not.toHaveBeenCalled()

    cleanup()

    const thresholdReady = makeOrder({
      id: 'order-50',
      order_number: 'BL-050',
      total_amount: '50.00',
      subtotal: '50.00',
      commission_amount: '2.50',
      restaurant_amount: '47.50',
      pickup_otp_required: true,
      order_status: 'ready_for_pickup',
      pickup_code: '6291',
      pickup_code_expires_at: '2099-12-05T10:30:00.000Z',
    })
    vi.mocked(fetchMyOrders).mockResolvedValue([thresholdReady])
    vi.mocked(fetchOrder).mockResolvedValue(thresholdReady)
    vi.mocked(fetchMyOrderPickupCode).mockResolvedValueOnce({
      order_id: 'order-50',
      order_number: 'BL-050',
      order_status: 'ready_for_pickup',
      pickup_otp_required: true,
      pickup_code: '6291',
      expires_at: '2099-12-05T10:30:00.000Z',
      redeemed_at: null,
      disabled: false,
      reissued_at: null,
    })

    renderCustomerOrdersPage('/orders/order-50')

    expect(await screen.findByTestId('customer-pickup-code-card')).toHaveTextContent('6291')
    expect(screen.queryByTestId('customer-pickup-ready-no-otp')).not.toBeInTheDocument()
  })

  it('safely wraps long order IDs, copies full ID, shows vendor type Shop & historical pickup location', async () => {
    const user = userEvent.setup()
    const writeTextMock = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: writeTextMock },
      configurable: true,
    })

    const longOrderId = 'BL-8F9A7B6C5D4E3F2A1B0C9D8E7F6A5B4C'
    const historicalShopOrder = makeOrder({
      id: 'order-long-1',
      order_number: longOrderId,
      restaurant: {
        name: 'Hostel Corner Mart',
        slug: 'hostel-corner-mart',
        vendor_type: 'shop',
      },
      order_status: 'preparing',
      payment_status: 'success',
      order_location_type: 'campus',
      customer_location: 'Library Courtyard',
      total_amount: '140.00',
    })

    vi.mocked(fetchMyOrders).mockResolvedValue([historicalShopOrder])
    vi.mocked(fetchOrder).mockResolvedValue(historicalShopOrder)

    renderCustomerOrdersPage()

    const heading = await screen.findByRole('heading', { name: longOrderId })
    expect(heading).toHaveClass('break-all')
    expect(screen.getAllByText('Shop').length).toBeGreaterThanOrEqual(2)
    expect(screen.queryByText(/Campus Shop/i)).not.toBeInTheDocument()
    expect(screen.getByText('Library Courtyard')).toBeInTheDocument()
    expect(screen.getAllByText(/Payment: success/i).length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText(/2 × Veg Bowl/).length).toBeGreaterThanOrEqual(1)

    const copyButtons = screen.getAllByRole('button', { name: 'Copy order ID' })
    await user.click(copyButtons[0])
    expect(writeTextMock).toHaveBeenCalledWith(longOrderId)
    expect(await screen.findByText('Copied')).toBeInTheDocument()
  })
})
