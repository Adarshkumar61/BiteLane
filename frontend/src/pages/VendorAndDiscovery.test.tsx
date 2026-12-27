import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@supabase/supabase-js'
import { AuthContext, type AuthContextValue } from '@/auth/AuthContext'
import { LandingPage } from '@/pages/LandingPage'
import { PublicRestaurantPage } from '@/pages/PublicRestaurantPage'
import { RestaurantApplicationPage } from '@/pages/RestaurantApplicationPage'
import { RestaurantManagementPage } from '@/pages/RestaurantManagementPage'
import {
  fetchMyOnboardingApplications,
  fetchMyRestaurants,
  fetchPublicRestaurant,
  fetchPublicRestaurants,
  fetchRestaurant,
  fetchRestaurantCategories,
  fetchRestaurantMenuItems,
  patchOnboardingApplication,
  startOrResumeOnboarding,
  updateRestaurantMenuItemAvailability,
} from '@/lib/api'
import { useCartStore } from '@/stores/cart-store'
import type { PublicRestaurant, PublicRestaurantMenu, RestaurantMenuItem } from '@/types'

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    fetchMyOnboardingApplications: vi.fn(),
    fetchMyRestaurants: vi.fn(),
    patchOnboardingApplication: vi.fn(),
    startOrResumeOnboarding: vi.fn(),
    fetchPublicRestaurant: vi.fn(),
    fetchPublicRestaurants: vi.fn(),
    fetchRestaurant: vi.fn(),
    fetchRestaurantCategories: vi.fn(),
    fetchRestaurantMenuItems: vi.fn(),
    updateRestaurantMenuItemAvailability: vi.fn(),
  }
})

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
      email: `${id}@example.com`,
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

describe('Vendor onboarding, catalog discovery, fallback images, and stock controls', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useCartStore.getState().clearCart()
  })

  afterEach(() => {
    cleanup()
    useCartStore.getState().clearCart()
  })

  it('requires an admin invite link when no draft exists and supports bilingual EN/HI wizard resume', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchMyOnboardingApplications).mockResolvedValue([])

    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={makeAuthValue(makeSession('owner-1'))}>
          <MemoryRouter initialEntries={['/partner/apply']}>
            <RestaurantApplicationPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(
      await screen.findByText('An admin invite link is required to start vendor onboarding.'),
    ).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'हिं' }))
    expect(
      await screen.findByText('नया पंजीकरण शुरू करने के लिए एडमिन का आमंत्रण लिंक ज़रूरी है।'),
    ).toBeInTheDocument()
  })

  it('starts onboarding from URL fragment #invite= and autosaves person step', async () => {
    const user = userEvent.setup()
    window.location.hash = '#invite=test-invite-token-123'
    vi.mocked(fetchMyOnboardingApplications).mockResolvedValue([])
    vi.mocked(startOrResumeOnboarding).mockResolvedValueOnce({
      id: 'app-shop-1',
      name: 'Draft Vendor 1234',
      slug: 'draft-vendor-1234',
      vendor_type: 'shop',
      description: null,
      address: null,
      phone: null,
      owner_full_name: null,
      onboarding_step: 'person',
      preferred_language: 'en',
      fssai_status: 'not_started',
      status: 'pending',
      created_at: '2026-12-12T07:00:00.000Z',
      updated_at: '2026-12-12T07:00:00.000Z',
    })
    vi.mocked(patchOnboardingApplication).mockResolvedValueOnce({
      id: 'app-shop-1',
      name: 'Draft Vendor 1234',
      slug: 'draft-vendor-1234',
      vendor_type: 'shop',
      description: null,
      address: null,
      phone: '9876543210',
      owner_full_name: 'Ramesh Kumar',
      onboarding_step: 'shop',
      preferred_language: 'en',
      fssai_status: 'not_started',
      status: 'pending',
      created_at: '2026-12-12T07:00:00.000Z',
      updated_at: '2026-12-12T07:00:00.000Z',
    })

    try {
      render(
        <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
          <AuthContext.Provider value={makeAuthValue(makeSession('owner-1'))}>
            <MemoryRouter initialEntries={['/partner/apply']}>
              <RestaurantApplicationPage />
            </MemoryRouter>
          </AuthContext.Provider>
        </QueryClientProvider>,
      )

      const nameInput = await screen.findByLabelText('Owner full name')
      await user.type(nameInput, 'Ramesh Kumar')
      await user.click(screen.getByRole('button', { name: 'Save & Continue' }))

      await waitFor(() => {
        expect(startOrResumeOnboarding).toHaveBeenCalledWith({
          invite_token: 'test-invite-token-123',
          preferred_language: 'en',
        })
        expect(patchOnboardingApplication).toHaveBeenCalledWith('app-shop-1', {
          preferred_language: 'en',
          onboarding_step: 'shop',
          owner_full_name: 'Ramesh Kumar',
          phone: undefined,
        })
      })
      expect(await screen.findByText('Shop or kitchen details')).toBeInTheDocument()
    } finally {
      window.location.hash = ''
    }
  })

  it('filters customer discovery into Shops, Restaurants, and Street Food tabs without Campus Shop wording', async () => {
    const user = userEvent.setup()
    const vendors: PublicRestaurant[] = [
      {
        name: 'Mart Nine',
        slug: 'mart-nine',
        vendor_type: 'shop',
        description: 'Maggi & cold drinks',
        address: 'Block C',
        logo_url: null,
      },
      {
        name: 'Campus Bistro',
        slug: 'campus-bistro',
        vendor_type: 'restaurant',
        description: 'North Indian meals',
        address: 'Student Union',
        logo_url: null,
      },
      {
        name: 'Raju Chaat Tapri',
        slug: 'raju-chaat-tapri',
        vendor_type: 'street_food',
        description: 'Momos and chaat',
        address: 'East Gate',
        logo_url: null,
      },
    ]
    vi.mocked(fetchPublicRestaurants).mockResolvedValueOnce(vendors)

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuthValue(null)}>
          <MemoryRouter>
            <LandingPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Mart Nine')).toBeInTheDocument()
    expect(screen.getByText('Campus Bistro')).toBeInTheDocument()
    expect(screen.getByText('Raju Chaat Tapri')).toBeInTheDocument()

    expect(screen.queryByText(/Campus Shops?/i)).not.toBeInTheDocument()
    await user.click(screen.getByRole('tab', { name: /^Shops \(1\)/i }))
    expect(screen.getByText('Mart Nine')).toBeInTheDocument()
    expect(screen.queryByText('Campus Bistro')).not.toBeInTheDocument()
    expect(screen.queryByText('Raju Chaat Tapri')).not.toBeInTheDocument()

    await user.click(screen.getByRole('tab', { name: /Street Food \(1\)/i }))
    expect(screen.getByText('Raju Chaat Tapri')).toBeInTheDocument()
    expect(screen.queryByText('Mart Nine')).not.toBeInTheDocument()
  })

  it('renders Out of Stock items as disabled and falls back cleanly on broken item image URLs', async () => {
    const menu: PublicRestaurantMenu = {
      restaurant: {
        name: 'Mart Nine',
        slug: 'mart-nine',
        vendor_type: 'shop',
        description: 'Campus essentials & Maggi',
        address: 'Block C',
        logo_url: null,
      },
      categories: [
        {
          name: 'Maggi, Chai & Hot Snacks',
          display_order: 2,
          items: [
            {
              id: 'item-maggi',
              name: 'Hot Prepared Masala Maggi',
              description: 'Hot bowl',
              price: '40.00',
              image_url: 'https://broken.invalid/maggi.jpg',
              is_available: true,
            },
            {
              id: 'item-chai',
              name: 'Masala Chai',
              description: 'Fresh tea',
              price: '10.00',
              image_url: null,
              is_available: false,
            },
          ],
        },
      ],
      uncategorized_items: [],
    }
    vi.mocked(fetchPublicRestaurant).mockResolvedValueOnce(menu)

    const { container } = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuthValue(null)}>
          <MemoryRouter initialEntries={['/r/mart-nine']}>
            <Routes>
              <Route path="/r/:slug" element={<PublicRestaurantPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Hot Prepared Masala Maggi')).toBeInTheDocument()
    expect(fetchPublicRestaurant).toHaveBeenCalledWith(
      'mart-nine',
      expect.objectContaining({ includeUnavailable: true }),
    )

    const addButtons = screen.getAllByRole('button', { name: 'ADD' })
    expect(addButtons).toHaveLength(1)
    expect(addButtons[0]).not.toBeDisabled()

    const outOfStockBtn = screen.getByRole('button', { name: 'Out of Stock' })
    expect(outOfStockBtn).toBeDisabled()
    fireEvent.click(outOfStockBtn)
    expect(useCartStore.getState().items).toEqual([])

    const images = container.querySelectorAll('img')
    expect(images).toHaveLength(2)
    expect(images[0]).toHaveAttribute('loading', 'lazy')
    expect(images[0]).toHaveAttribute('decoding', 'async')
    expect(images[0]).toHaveClass('aspect-square', 'object-cover')
    expect(images[0]).toHaveAttribute('src', 'https://broken.invalid/maggi.jpg')
    expect(images[1]).toHaveAttribute('src', '/catalog/masala-chai.webp')
    fireEvent.error(images[0])
    await waitFor(() => {
      expect(container.querySelectorAll('img')[0]).toHaveAttribute(
        'src',
        '/catalog/masala-maggi.webp',
      )
    })
    fireEvent.error(container.querySelectorAll('img')[0])
    await waitFor(() => {
      expect(container.querySelectorAll('img')[0]).toHaveAttribute(
        'src',
        '/images/defaults/maggi-noodles.svg',
      )
    })
    fireEvent.error(container.querySelectorAll('img')[0])
    await waitFor(() => {
      expect(container.querySelectorAll('img')).toHaveLength(1)
    })
  })

  it('shows 1-click Mark Out of Stock and Mark Available buttons with instant optimistic update', async () => {
    const user = userEvent.setup()
    const item: RestaurantMenuItem = {
      id: 'item-1',
      restaurant_id: 'rest-1',
      category_id: null,
      name: 'Hot Prepared Masala Maggi',
      description: null,
      price: '40.00',
      image_url: null,
      is_available: true,
    }
    vi.mocked(fetchMyRestaurants).mockResolvedValue([
      { id: 'rest-1', name: 'Mart Nine', vendor_type: 'shop', status: 'approved', role: 'owner' },
    ])
    vi.mocked(fetchRestaurant).mockResolvedValue({
      id: 'rest-1',
      name: 'Mart Nine',
      slug: 'mart-nine',
      vendor_type: 'shop',
      description: null,
      address: 'Block C',
      phone: null,
      logo_url: null,
      status: 'approved',
      created_at: '2026-12-12T07:00:00.000Z',
      updated_at: '2026-12-12T07:00:00.000Z',
    })
    vi.mocked(fetchRestaurantCategories).mockResolvedValue([])
    vi.mocked(fetchRestaurantMenuItems).mockResolvedValue([item])
    vi.mocked(updateRestaurantMenuItemAvailability).mockResolvedValueOnce({
      ...item,
      is_available: false,
    })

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

    expect(await screen.findByText('In Stock')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Mark Out of Stock' }))

    expect(await screen.findByText('Out of Stock')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Mark Available' })).toBeInTheDocument()
  })

  it('displays newly seeded unavailable items as Out of Stock and activates them on Mark Available click', async () => {
    const user = userEvent.setup()
    const seededItem: RestaurantMenuItem = {
      id: 'item-seeded-1',
      restaurant_id: 'rest-1',
      category_id: null,
      name: 'Masala Chai',
      description: 'Fresh brewed Indian spiced tea.',
      price: '10.00',
      image_url: null,
      is_available: false,
    }
    vi.mocked(fetchMyRestaurants).mockResolvedValue([
      { id: 'rest-1', name: 'Mart Nine', vendor_type: 'shop', status: 'approved', role: 'staff' },
    ])
    vi.mocked(fetchRestaurant).mockResolvedValue({
      id: 'rest-1',
      name: 'Mart Nine',
      slug: 'mart-nine',
      vendor_type: 'shop',
      description: null,
      address: 'Block C',
      phone: null,
      logo_url: null,
      status: 'approved',
      created_at: '2026-12-12T07:00:00.000Z',
      updated_at: '2026-12-12T07:00:00.000Z',
    })
    vi.mocked(fetchRestaurantCategories).mockResolvedValue([])
    vi.mocked(fetchRestaurantMenuItems).mockResolvedValue([seededItem])
    vi.mocked(updateRestaurantMenuItemAvailability).mockResolvedValueOnce({
      ...seededItem,
      is_available: true,
    })

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={makeAuthValue(makeSession('staff-1'))}>
          <MemoryRouter initialEntries={['/restaurants/rest-1']}>
            <Routes>
              <Route path="/restaurants/:restaurantId" element={<RestaurantManagementPage />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Out of Stock')).toBeInTheDocument()
    const activateButton = screen.getByRole('button', { name: 'Mark Available' })
    await user.click(activateButton)

    await waitFor(() => {
      expect(updateRestaurantMenuItemAvailability).toHaveBeenCalledWith(
        'rest-1',
        'item-seeded-1',
        true,
      )
    })
    expect(await screen.findByText('In Stock')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Mark Out of Stock' })).toBeInTheDocument()
  })
})
