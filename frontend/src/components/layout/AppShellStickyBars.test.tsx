import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@supabase/supabase-js'
import { AuthContext, type AuthContextValue } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { fetchCurrentProfile, fetchMyOrders, fetchPublicRestaurant } from '@/lib/api'
import { useCartStore } from '@/stores/cart-store'
import type { CustomerOrder, Profile } from '@/types'

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    fetchCurrentProfile: vi.fn(),
    fetchMyOrders: vi.fn(),
    fetchPublicRestaurant: vi.fn(),
  }
})

const customerSession: Session = {
  access_token: 'tok-cust',
  refresh_token: 'ref-cust',
  expires_in: 3600,
  expires_at: 1_900_000_000,
  token_type: 'bearer',
  user: {
    id: 'cust-1',
    app_metadata: {},
    user_metadata: { full_name: 'Student Customer' },
    aud: 'authenticated',
    created_at: '2026-01-01T00:00:00.000Z',
  },
}

const customerProfile: Profile = {
  id: 'cust-1',
  full_name: 'Student Customer',
  email: 'student@campus.edu',
  phone: '+919876543210',
  phone_verified: false,
  verified_phone: null,
  phone_verified_at: null,
  role: 'customer',
  has_restaurant_access: false,
  default_location_type: 'campus',
  default_location: 'University Main Gate',
  profile_completed_at: '2026-12-01T00:00:00.000Z',
  profile_completed: true,
}

function makeOrder(overrides: Partial<CustomerOrder> = {}): CustomerOrder {
  return {
    id: 'ord-active-1',
    order_number: 'BL-101',
    restaurant: { name: 'Campus Cafe', slug: 'campus-cafe', vendor_type: 'restaurant' },
    subtotal: '120.00',
    commission_amount: '6.00',
    restaurant_amount: '114.00',
    total_amount: '120.00',
    order_status: 'ready_for_pickup',
    payment_status: 'success',
    order_location_type: 'campus',
    customer_location: 'University Main Gate',
    special_instructions: null,
    pickup_otp_required: true,
    pickup_code: '4821',
    created_at: '2026-12-20T10:00:00Z',
    updated_at: '2026-12-20T10:05:00Z',
    items: [
      {
        menu_item_id: 'item-1',
        item_name: 'Masala Maggi',
        unit_price: '60.00',
        quantity: 2,
        line_total: '120.00',
      },
    ],
    ...overrides,
  }
}

function renderShell(route = '/') {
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
        <MemoryRouter initialEntries={[route]}>
          <AppShell>
            <div>Main content</div>
          </AppShell>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

describe('AppShell sticky active order & cart bars', () => {
  beforeEach(() => {
    useCartStore.getState().clearCart()
    vi.mocked(fetchCurrentProfile).mockResolvedValue(customerProfile)
    vi.mocked(fetchPublicRestaurant).mockResolvedValue({
      restaurant: {
        name: 'Campus Cafe',
        slug: 'campus-cafe',
        description: null,
        address: null,
        vendor_type: 'restaurant',
        logo_url: null,
        is_closed: false,
      },
      categories: [
        {
          name: 'Snacks',
          display_order: 1,
          items: [
            {
              id: 'item-1',
              name: 'Masala Maggi',
              description: null,
              price: '60.00',
              is_available: true,
              image_url: null,
            },
          ],
        },
      ],
      uncategorized_items: [],
    })
  })

  afterEach(() => {
    cleanup()
    useCartStore.getState().clearCart()
    vi.clearAllMocks()
  })

  it('shows StickyActiveOrderBar when cart is empty and an active paid order exists', async () => {
    vi.mocked(fetchMyOrders).mockResolvedValue([makeOrder()])
    const { container } = renderShell('/')

    const activeBar = await screen.findByLabelText('Live active order status')
    expect(activeBar).toBeInTheDocument()
    expect(activeBar).toHaveTextContent('OTP 4821')
    expect(screen.queryByRole('region', { name: 'Cart summary' })).not.toBeInTheDocument()
    expect(activeBar.className).toContain('bottom-0')

    const shellRoot = container.firstElementChild as HTMLElement
    expect(shellRoot.className).toContain('pb-[calc(6rem+env(safe-area-inset-bottom))]')
    expect(shellRoot.className).toContain('sm:pb-[calc(6.5rem+env(safe-area-inset-bottom))]')
  })

  it('renders both StickyActiveOrderBar and StickyCartBar stacked without fixed-position overlap when both are applicable', async () => {
    vi.mocked(fetchMyOrders).mockResolvedValue([makeOrder()])
    useCartStore.getState().addItem('campus-cafe', 'item-1')
    useCartStore.getState().setQuantity('item-1', 2)
    const { container } = renderShell('/r/campus-cafe')

    const activeBar = await screen.findByLabelText('Live active order status')
    const cartBar = await screen.findByRole('region', { name: 'Cart summary' })
    expect(activeBar).toBeInTheDocument()
    expect(cartBar).toBeInTheDocument()

    // Active order bar elevates cleanly above the bottom cart bar on mobile and sm+.
    expect(activeBar.className).toContain('bottom-[calc(4.75rem+env(safe-area-inset-bottom))]')
    expect(activeBar.className).toContain('sm:bottom-[calc(5.25rem+env(safe-area-inset-bottom))]')
    expect(cartBar.className).toContain('bottom-0')

    // AppShell reserves vertical clearance above both stacked bars on mobile and sm+.
    const shellRoot = container.firstElementChild as HTMLElement
    expect(shellRoot.className).toContain('pb-[calc(10rem+env(safe-area-inset-bottom))]')
    expect(shellRoot.className).toContain('sm:pb-[calc(11rem+env(safe-area-inset-bottom))]')
  })

  it('shows only StickyCartBar when cart is non-empty and no active order exists', async () => {
    vi.mocked(fetchMyOrders).mockResolvedValue([
      makeOrder({ order_status: 'completed', pickup_code: null }),
    ])
    useCartStore.getState().addItem('campus-cafe', 'item-1')
    const { container } = renderShell('/')

    expect(await screen.findByRole('region', { name: 'Cart summary' })).toBeInTheDocument()
    await waitFor(() => {
      expect(screen.queryByLabelText('Live active order status')).not.toBeInTheDocument()
    })

    const shellRoot = container.firstElementChild as HTMLElement
    expect(shellRoot.className).toContain('pb-[calc(7.5rem+env(safe-area-inset-bottom))]')
    expect(shellRoot.className).toContain('sm:pb-[calc(5.5rem+env(safe-area-inset-bottom))]')
  })

  it('renders neither sticky bar when cart is empty and no eligible active order exists', async () => {
    vi.mocked(fetchMyOrders).mockResolvedValue([
      makeOrder({ payment_status: 'pending', order_status: 'pending_acceptance' }),
    ])
    const { container } = renderShell('/')

    await waitFor(() => {
      expect(fetchMyOrders).toHaveBeenCalled()
    })
    expect(screen.queryByLabelText('Live active order status')).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Cart summary' })).not.toBeInTheDocument()

    const shellRoot = container.firstElementChild as HTMLElement
    expect(shellRoot.className).toContain('pb-[calc(5.5rem+env(safe-area-inset-bottom))]')
    expect(shellRoot.className).not.toContain('pb-[calc(10rem+env(safe-area-inset-bottom))]')
    expect(shellRoot.className).not.toContain('pb-[calc(7.5rem+env(safe-area-inset-bottom))]')
  })
})
