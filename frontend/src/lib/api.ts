import { env } from '@/lib/env'
import { supabase } from '@/lib/supabase'
import type {
  Profile,
  MenuCategory,
  MenuCategoryCreate,
  MenuCategoryUpdate,
  RestaurantApplication,
  RestaurantApplicationInput,
  RestaurantMembership,
  RestaurantMenuItem,
  RestaurantMenuItemCreate,
  RestaurantMenuItemUpdate,
  RestaurantProfile,
  RestaurantProfileUpdate,
  PublicRestaurant,
  PublicRestaurantMenu,
  CustomerOrder,
  OrderCreateRequest,
  PaymentAttempt,
  CheckoutVerification,
} from '@/types'

export type HealthResponse = {
  status: string
  service: string
  environment: string
  version: string
}

export class ApiError extends Error {
  readonly status: number

  constructor(
    status: number,
    message: string,
  ) {
    super(message)
    this.status = status
    this.name = 'ApiError'
  }
}

function getErrorMessage(status: number): string {
  switch (status) {
    case 401:
      return 'Please sign in again to continue.'
    case 403:
      return 'You do not have permission to perform this action.'
    case 404:
      return 'The requested restaurant or menu resource could not be found.'
    case 409:
      return 'This change conflicts with existing data. Check the details and try again.'
    case 422:
      return 'Some submitted details are invalid. Please review the form.'
    default:
      return 'The request could not be completed. Please try again.'
  }
}

async function authenticatedRequest<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  if (!env.apiBaseUrl) {
    throw new Error('VITE_API_BASE_URL is not configured.')
  }
  if (!supabase) {
    throw new ApiError(401, getErrorMessage(401))
  }

  const { data, error } = await supabase.auth.getSession()
  if (error || !data.session) {
    throw new ApiError(401, getErrorMessage(401))
  }

  const headers = new Headers(init.headers)
  headers.set('Authorization', `Bearer ${data.session.access_token}`)
  if (init.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }

  const response = await fetch(
    `${env.apiBaseUrl.replace(/\/$/, '')}${path}`,
    { ...init, headers },
  )
  if (!response.ok) {
    throw new ApiError(response.status, getErrorMessage(response.status))
  }
  if (response.status === 204) {
    return undefined as T
  }
  return (await response.json()) as T
}

async function publicRequest<T>(path: string): Promise<T> {
  if (!env.apiBaseUrl) {
    throw new Error('VITE_API_BASE_URL is not configured.')
  }

  const response = await fetch(
    `${env.apiBaseUrl.replace(/\/$/, '')}${path}`,
  )
  if (!response.ok) {
    throw new ApiError(response.status, getErrorMessage(response.status))
  }
  return (await response.json()) as T
}

export function fetchCurrentProfile(): Promise<Profile> {
  return authenticatedRequest<Profile>('/auth/me')
}

export function fetchPublicRestaurants(): Promise<PublicRestaurant[]> {
  return publicRequest<PublicRestaurant[]>('/public/restaurants')
}

export function fetchPublicRestaurant(slug: string): Promise<PublicRestaurantMenu> {
  return publicRequest<PublicRestaurantMenu>(
    `/public/restaurants/${encodeURIComponent(slug)}`,
  )
}

export function createOrder(
  order: OrderCreateRequest,
  idempotencyKey: string,
): Promise<CustomerOrder> {
  return authenticatedRequest<CustomerOrder>('/orders', {
    method: 'POST',
    headers: { 'Idempotency-Key': idempotencyKey },
    body: JSON.stringify(order),
  })
}

export function fetchMyOrders(): Promise<CustomerOrder[]> {
  return authenticatedRequest<CustomerOrder[]>('/orders/mine')
}

export function fetchOrder(orderId: string): Promise<CustomerOrder> {
  return authenticatedRequest<CustomerOrder>(
    `/orders/${encodeURIComponent(orderId)}`,
  )
}

export function startPaymentAttempt(
  orderId: string,
  idempotencyKey: string,
): Promise<PaymentAttempt> {
  return authenticatedRequest<PaymentAttempt>(
    `/orders/${encodeURIComponent(orderId)}/payments`,
    {
      method: 'POST',
      headers: { 'Idempotency-Key': idempotencyKey },
    },
  )
}

export function fetchPaymentAttempt(
  orderId: string,
  paymentId: string,
): Promise<PaymentAttempt> {
  return authenticatedRequest<PaymentAttempt>(
    `/orders/${encodeURIComponent(orderId)}/payments/${encodeURIComponent(paymentId)}`,
  )
}

export function verifyPaymentAttempt(
  orderId: string,
  paymentId: string,
  result: CheckoutVerification,
): Promise<PaymentAttempt> {
  return authenticatedRequest<PaymentAttempt>(
    `/orders/${encodeURIComponent(orderId)}/payments/${encodeURIComponent(paymentId)}/verify`,
    { method: 'POST', body: JSON.stringify(result) },
  )
}

export function createRestaurantApplication(
  application: RestaurantApplicationInput,
): Promise<RestaurantApplication> {
  return authenticatedRequest<RestaurantApplication>('/restaurant-applications', {
    method: 'POST',
    body: JSON.stringify(application),
  })
}

export function fetchMyRestaurantApplications(): Promise<RestaurantApplication[]> {
  return authenticatedRequest<RestaurantApplication[]>('/restaurant-applications/mine')
}

export function fetchAdminRestaurantApplications(): Promise<RestaurantApplication[]> {
  return authenticatedRequest<RestaurantApplication[]>(
    '/admin/restaurant-applications?status=pending',
  )
}

export function decideRestaurantApplication(
  restaurantId: string,
  decision: 'approve' | 'reject',
): Promise<RestaurantApplication> {
  return authenticatedRequest<RestaurantApplication>(
    `/admin/restaurant-applications/${encodeURIComponent(restaurantId)}/${decision}`,
    { method: 'POST' },
  )
}

export function fetchMyRestaurants(): Promise<RestaurantMembership[]> {
  return authenticatedRequest<RestaurantMembership[]>('/restaurants/mine')
}

export function fetchRestaurant(
  restaurantId: string,
): Promise<RestaurantProfile> {
  return authenticatedRequest<RestaurantProfile>(
    `/restaurants/${encodeURIComponent(restaurantId)}`,
  )
}

export function updateRestaurant(
  restaurantId: string,
  changes: RestaurantProfileUpdate,
): Promise<RestaurantProfile> {
  return authenticatedRequest<RestaurantProfile>(
    `/restaurants/${encodeURIComponent(restaurantId)}`,
    { method: 'PATCH', body: JSON.stringify(changes) },
  )
}

export function fetchRestaurantCategories(
  restaurantId: string,
): Promise<MenuCategory[]> {
  return authenticatedRequest<MenuCategory[]>(
    `/restaurants/${encodeURIComponent(restaurantId)}/menu/categories`,
  )
}

export function createRestaurantCategory(
  restaurantId: string,
  category: MenuCategoryCreate,
): Promise<MenuCategory> {
  return authenticatedRequest<MenuCategory>(
    `/restaurants/${encodeURIComponent(restaurantId)}/menu/categories`,
    { method: 'POST', body: JSON.stringify(category) },
  )
}

export function updateRestaurantCategory(
  restaurantId: string,
  categoryId: string,
  changes: MenuCategoryUpdate,
): Promise<MenuCategory> {
  return authenticatedRequest<MenuCategory>(
    `/restaurants/${encodeURIComponent(restaurantId)}/menu/categories/${encodeURIComponent(categoryId)}`,
    { method: 'PATCH', body: JSON.stringify(changes) },
  )
}

export function deleteRestaurantCategory(
  restaurantId: string,
  categoryId: string,
): Promise<void> {
  return authenticatedRequest<void>(
    `/restaurants/${encodeURIComponent(restaurantId)}/menu/categories/${encodeURIComponent(categoryId)}`,
    { method: 'DELETE' },
  )
}

export function fetchRestaurantMenuItems(
  restaurantId: string,
): Promise<RestaurantMenuItem[]> {
  return authenticatedRequest<RestaurantMenuItem[]>(
    `/restaurants/${encodeURIComponent(restaurantId)}/menu/items`,
  )
}

export function createRestaurantMenuItem(
  restaurantId: string,
  item: RestaurantMenuItemCreate,
): Promise<RestaurantMenuItem> {
  return authenticatedRequest<RestaurantMenuItem>(
    `/restaurants/${encodeURIComponent(restaurantId)}/menu/items`,
    { method: 'POST', body: JSON.stringify(item) },
  )
}

export function updateRestaurantMenuItem(
  restaurantId: string,
  itemId: string,
  changes: RestaurantMenuItemUpdate,
): Promise<RestaurantMenuItem> {
  return authenticatedRequest<RestaurantMenuItem>(
    `/restaurants/${encodeURIComponent(restaurantId)}/menu/items/${encodeURIComponent(itemId)}`,
    { method: 'PATCH', body: JSON.stringify(changes) },
  )
}

export function deleteRestaurantMenuItem(
  restaurantId: string,
  itemId: string,
): Promise<void> {
  return authenticatedRequest<void>(
    `/restaurants/${encodeURIComponent(restaurantId)}/menu/items/${encodeURIComponent(itemId)}`,
    { method: 'DELETE' },
  )
}

export function updateRestaurantMenuItemAvailability(
  restaurantId: string,
  itemId: string,
  isAvailable: boolean,
): Promise<RestaurantMenuItem> {
  return authenticatedRequest<RestaurantMenuItem>(
    `/restaurants/${encodeURIComponent(restaurantId)}/menu/items/${encodeURIComponent(itemId)}/availability`,
    { method: 'PATCH', body: JSON.stringify({ is_available: isAvailable }) },
  )
}

export async function fetchHealth(): Promise<HealthResponse> {
  if (!env.apiBaseUrl) {
    throw new Error('VITE_API_BASE_URL is not configured')
  }

  const response = await fetch(`${env.apiBaseUrl.replace(/\/$/, '')}/health`)
  if (!response.ok) {
    throw new Error(`Health check failed (${response.status})`)
  }
  return (await response.json()) as HealthResponse
}
