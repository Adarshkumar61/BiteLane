import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AuthContext, type AuthContextValue } from '@/auth/AuthContext'
import { ItemThumbnail } from '@/components/menu/ItemThumbnail'
import { CartPage } from '@/pages/CartPage'
import { LandingPage } from '@/pages/LandingPage'
import { PublicRestaurantPage } from '@/pages/PublicRestaurantPage'
import { fetchPublicRestaurant, fetchPublicRestaurants } from '@/lib/api'
import { MAX_ITEM_QUANTITY, useCartStore } from '@/stores/cart-store'
import type { PublicRestaurant, PublicRestaurantMenu } from '@/types'

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    fetchPublicRestaurant: vi.fn(),
    fetchPublicRestaurants: vi.fn(),
  }
})

function makeGuestAuth(): AuthContextValue {
  return {
    session: null,
    loading: false,
    isConfigured: true,
    initializationError: null,
    signInWithGoogle: vi.fn(),
    signOut: vi.fn(),
  }
}

const sampleVendor: PublicRestaurant = {
  name: 'Mart Nine',
  slug: 'mart-nine',
  vendor_type: 'shop',
  description: 'Snacks, Maggi, chai, cold drinks & daily essentials',
  address: 'Hostel 4 Ground Floor',
  logo_url: null,
}

const sampleMenu: PublicRestaurantMenu = {
  restaurant: sampleVendor,
  categories: [
    {
      name: 'Maggi, Chai & Hot Snacks',
      display_order: 2,
      items: [
        {
          id: 'item-maggi',
          name: 'Hot Prepared Masala Maggi',
          description: 'Steaming hot bowl',
          price: '40.00',
          image_url: 'https://cdn.example.com/maggi.jpg',
          is_available: true,
        },
        {
          id: 'item-chai',
          name: 'Masala Chai',
          description: 'Fresh ginger spiced tea',
          price: '10.00',
          image_url: null,
          is_available: false,
        },
      ],
    },
  ],
  uncategorized_items: [],
}

describe('Customer UI/UX upgrades: ADD stepper, sticky cart bar, thumbnails, and guest cart safety', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    useCartStore.getState().resetCheckout()
    useCartStore.getState().clearCart()
  })

  afterEach(() => {
    cleanup()
    localStorage.clear()
    useCartStore.getState().resetCheckout()
    useCartStore.getState().clearCart()
  })

  it('supports guest browsing, ADD -> stepper transitions, max-20 cap, decrement removal, sticky cart bar, and cart sign-in gate', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchPublicRestaurants).mockResolvedValue([sampleVendor])
    vi.mocked(fetchPublicRestaurant).mockResolvedValue(sampleMenu)

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeGuestAuth()}>
          <MemoryRouter initialEntries={['/r/mart-nine']}>
            <Routes>
              <Route path="/" element={<LandingPage />} />
              <Route path="/r/:slug" element={<PublicRestaurantPage />} />
              <Route path="/cart" element={<CartPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Hot Prepared Masala Maggi')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Cart summary' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Out of Stock' })).toBeDisabled()

    // Click ADD -> transitions immediately into centered [ - 1 + ] stepper + StickyCartBar, even if an order request started.
    useCartStore.getState().setCheckoutProgress({
      ownerId: 'user-1',
      orderIdempotencyKey: 'order-req-1',
      orderId: 'order-pending-1',
    })
    await user.click(screen.getByRole('button', { name: 'ADD' }))
    expect(screen.queryByRole('button', { name: 'ADD' })).not.toBeInTheDocument()
    expect(screen.getByText('In cart')).toBeInTheDocument()
    expect(useCartStore.getState().checkout.orderId).toBeNull()

    const cartBar = screen.getByRole('region', { name: 'Cart summary' })
    expect(cartBar).toHaveTextContent(/1 item · ₹40\.00/)
    expect(cartBar.className).toContain('safe-area-inset-bottom')
    expect(cartBar.parentElement?.className).toContain('pb-[calc(7.5rem+env(safe-area-inset-bottom))]')

    const incBtn = screen.getByRole('button', {
      name: 'Increase quantity of Hot Prepared Masala Maggi',
    })
    const decBtn = screen.getByRole('button', {
      name: 'Decrease quantity of Hot Prepared Masala Maggi',
    })

    await user.click(incBtn)
    expect(cartBar).toHaveTextContent(/2 items · ₹80\.00/)

    // Decrement back to 0 removes item cleanly and hides StickyCartBar.
    await user.click(decBtn)
    await user.click(decBtn)
    expect(useCartStore.getState().items).toEqual([])
    expect(screen.queryByRole('region', { name: 'Cart summary' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'ADD' })).toBeInTheDocument()

    // Add again and reach MAX_ITEM_QUANTITY (20) limit -> increment button disables.
    await user.click(screen.getByRole('button', { name: 'ADD' }))
    useCartStore.getState().setQuantity('item-maggi', MAX_ITEM_QUANTITY)
    const cappedInc = await screen.findByRole('button', {
      name: 'Increase quantity of Hot Prepared Masala Maggi',
    })
    expect(cappedInc).toBeDisabled()

    // Navigate to /cart as guest -> StickyCartBar hides and guest sees sign-in prompt before checkout.
    const viewCartLink = within(screen.getByRole('region', { name: 'Cart summary' })).getByRole(
      'link',
      { name: /View Cart/i },
    )
    await user.click(viewCartLink)
    expect(await screen.findByText('Your cart')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Cart summary' })).not.toBeInTheDocument()
    expect(
      screen.getByText('Sign in is required before an order can be created.'),
    ).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Sign in to continue' })).toHaveAttribute(
      'href',
      '/login',
    )
  })

  it('shows skeleton during thumbnail load, switches to curated local default images on error, and falls back to icon if default fails', () => {
    const { container, rerender } = render(
      <ItemThumbnail
        imageUrl="https://cdn.example.com/maggi.jpg"
        categoryName="Maggi, Chai & Hot Snacks"
        itemName="Hot Prepared Masala Maggi"
      />,
    )

    // Loading skeleton present before custom image load; disappears after load.
    expect(container.querySelector('.animate-pulse')).not.toBeNull()
    const img = container.querySelector('img')!
    expect(img).toHaveAttribute('loading', 'lazy')
    expect(img).toHaveAttribute('decoding', 'async')
    fireEvent.load(img)
    expect(container.querySelector('.animate-pulse')).toBeNull()

    // Broken custom URL falls back cleanly to local bundled product photo -> category SVG fallback -> Lucide icon.
    fireEvent.error(img)
    const bundledPhoto = container.querySelector('img')!
    expect(bundledPhoto).not.toBeNull()
    expect(bundledPhoto).toHaveAttribute('src', '/catalog/masala-maggi.webp')

    fireEvent.error(bundledPhoto)
    const defaultSvg = container.querySelector('img')!
    expect(defaultSvg).toHaveAttribute('src', '/images/defaults/maggi-noodles.svg')

    // Tertiary error on local default SVG safely renders Lucide icon fallback without infinite loop.
    fireEvent.error(defaultSvg)
    expect(container.querySelector('img')).toBeNull()
    expect(container.querySelector('svg')).not.toBeNull()

    // Curated local default image paths match across product groups when imageUrl is null.
    const defaultPathCases: Array<[string, string, string]> = [
      ['Biscuits & Chocolates', 'Britannia Good Day', '/catalog/biscuit-pack.webp'],
      ['Maggi, Chai & Hot Snacks', 'Hot Prepared Masala Maggi', '/catalog/masala-maggi.webp'],
      ['Maggi, Chai & Hot Snacks', 'Masala Chai', '/catalog/masala-chai.webp'],
      ['Chaat & Snacks', 'Pani Puri Chaat', '/catalog/pani-puri.webp'],
      ['Soaps & Daily Essentials', 'Dettol Soap', '/catalog/bath-soap.webp'],
      ['Beverages', 'Diet Coke Can', '/catalog/diet-coke.webp'],
    ]
    for (const [categoryName, itemName, expectedSrc] of defaultPathCases) {
      rerender(<ItemThumbnail imageUrl={null} categoryName={categoryName} itemName={itemName} />)
      expect(container.querySelector('img')).toHaveAttribute('src', expectedSrc)
    }

    // Icon badge styling still matches when both photo default and SVG default error.
    const iconCases: Array<[string, string, string]> = [
      ['Biscuits & Chocolates', 'Britannia Good Day', 'bg-yellow-50'],
      ['Maggi, Chai & Hot Snacks', 'Hot Prepared Masala Maggi', 'bg-orange-50'],
      ['Maggi, Chai & Hot Snacks', 'Masala Chai', 'bg-amber-50'],
      ['Chaat & Snacks', 'Pani Puri Chaat', 'bg-red-50'],
      ['Soaps & Daily Essentials', 'Dettol Soap', 'bg-sage/10'],
      ['Beverages', 'Diet Coke Can', 'bg-sky-50'],
    ]
    for (const [categoryName, itemName, expectedClass] of iconCases) {
      rerender(<ItemThumbnail imageUrl={null} categoryName={categoryName} itemName={itemName} />)
      // 1st error switches from /catalog/*.webp to /images/defaults/*.svg fallback
      fireEvent.error(container.querySelector('img')!)
      expect(container.querySelector('img')?.getAttribute('src')).toMatch(/^\/images\/defaults\//)
      // 2nd error falls back to Lucide icon badge
      fireEvent.error(container.querySelector('img')!)
      expect(container.firstElementChild?.className).toContain(expectedClass)
      expect(container.querySelector('svg')).not.toBeNull()
    }
  })

  it('does not display a partial subtotal when cart contains an unavailable or missing menu item', async () => {
    vi.mocked(fetchPublicRestaurants).mockResolvedValue([sampleVendor])
    vi.mocked(fetchPublicRestaurant).mockResolvedValue(sampleMenu)

    // Pre-populate mixed persisted cart: one available (₹40) + one unavailable (item-chai).
    useCartStore.setState({
      restaurantSlug: 'mart-nine',
      items: [
        { menuItemId: 'item-maggi', quantity: 1 },
        { menuItemId: 'item-chai', quantity: 1 },
      ],
    })

    const { rerender } = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeGuestAuth()}>
          <MemoryRouter initialEntries={['/']}>
            <Routes>
              <Route path="/" element={<LandingPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    const cartBar = await screen.findByRole('region', { name: 'Cart summary' })
    expect(await within(cartBar).findByText('Price unverified')).toBeInTheDocument()
    expect(cartBar).toHaveTextContent('2 items')
    expect(cartBar).toHaveTextContent('Some items unavailable or unpriced — review in cart')
    expect(cartBar).not.toHaveTextContent('₹40.00')
    expect(cartBar).not.toHaveTextContent('₹50.00')
    expect(cartBar).not.toHaveTextContent('Est. payable')

    // Also verify missing menu item ID alongside an available item omits partial subtotal.
    useCartStore.setState({
      restaurantSlug: 'mart-nine',
      items: [
        { menuItemId: 'item-maggi', quantity: 1 },
        { menuItemId: 'item-does-not-exist', quantity: 2 },
      ],
    })
    rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeGuestAuth()}>
          <MemoryRouter initialEntries={['/']}>
            <Routes>
              <Route path="/" element={<LandingPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    const updatedBar = await screen.findByRole('region', { name: 'Cart summary' })
    expect(updatedBar).toHaveTextContent('3 items')
    expect(updatedBar).toHaveTextContent('Price unverified')
    expect(updatedBar).not.toHaveTextContent('₹40.00')
  })
})
