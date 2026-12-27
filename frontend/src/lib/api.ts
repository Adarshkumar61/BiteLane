import { env } from '@/lib/env'
import { supabase } from '@/lib/supabase'
import { trackColdStartRequest } from '@/stores/backend-wake-store'
import type {
  Profile,
  ProfileUpdateInput,
  MenuCategory,
  MenuCategoryCreate,
  MenuCategoryUpdate,
  OnboardingPatchInput,
  RestaurantApplication,
  RestaurantApplicationInput,
  RestaurantDashboardSummary,
  RestaurantMembership,
  RestaurantMenuItem,
  RestaurantMenuItemCreate,
  RestaurantMenuItemUpdate,
  RestaurantProfile,
  RestaurantProfileUpdate,
  RestaurantStatus,
  VendorInviteCreated,
  VendorInviteSummary,
  VendorType,
  PublicRestaurant,
  PublicRestaurantMenu,
  CustomerOrder,
  OrderCreateRequest,
  OrderStatus,
  CustomerPickupCode,
  PaymentAttempt,
  PaymentStatus,
  CheckoutVerification,
  RestaurantOrder,
  PushStatus,
  PushSubscriptionRegistration,
  PushSubscriptionSummary,
  AdminOverview,
  AdminRestaurantSummary,
  AdminOrderSummary,
  AdminRefundsAndCommissionsResponse,
  AdminManualRefundResponse,
  AdminCustomerSummary,
  AdminAuditCategory,
  AdminAuditResponse,
  AdminAuditTargetType,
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
    case 400:
      return 'The request could not be processed. Check your input and try again.'
    case 401:
      return 'Please sign in again to continue.'
    case 403:
      return 'You do not have permission to perform this action.'
    case 404:
      return 'The requested resource could not be found.'
    case 409:
      return 'This change conflicts with existing data. Check the details and try again.'
    case 422:
      return 'Some submitted details are invalid. Please review the form.'
    case 429:
      return 'Too many attempts. Please wait a little before trying again.'
    case 503:
      return 'BiteLane is temporarily unavailable. Wait a moment and try again.'
    default:
      return 'The request could not be completed. Please try again.'
  }
}

async function readErrorMessage(response: Response): Promise<string> {
  if (response.status >= 400 && response.status < 500) {
    try {
      const body = (await response.json()) as { detail?: unknown }
      if (typeof body?.detail === 'string' && body.detail.trim()) {
        return body.detail
      }
    } catch {
      // Fall back to standard status message when body is not JSON.
    }
  }
  return getErrorMessage(response.status)
}

let inFlightSessionRefresh: Promise<string | null> | null = null

async function tryRefreshAccessToken(failedToken: string): Promise<string | null> {
  if (!supabase || typeof supabase.auth.refreshSession !== 'function') {
    return null
  }
  if (!inFlightSessionRefresh) {
    inFlightSessionRefresh = (async () => {
      try {
        const latest = await supabase.auth.getSession()
        const currentToken = latest.data.session?.access_token
        if (currentToken && currentToken !== failedToken) {
          return currentToken
        }
        const { data, error } = await supabase.auth.refreshSession()
        if (error || !data.session?.access_token) {
          return null
        }
        return data.session.access_token
      } catch {
        return null
      } finally {
        inFlightSessionRefresh = null
      }
    })()
  }
  return inFlightSessionRefresh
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

  const executeFetch = (token: string) => {
    const headers = new Headers(init.headers)
    headers.set('Authorization', `Bearer ${token}`)
    if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
      headers.set('Content-Type', 'application/json')
    }
    return trackColdStartRequest(
      fetch(`${env.apiBaseUrl.replace(/\/$/, '')}${path}`, {
        cache: 'no-store',
        ...init,
        headers,
      }),
    )
  }

  let response = await executeFetch(data.session.access_token)
  if (response.status === 401) {
    const refreshedToken = await tryRefreshAccessToken(data.session.access_token)
    if (refreshedToken) {
      response = await executeFetch(refreshedToken)
    }
  }
  if (!response.ok) {
    throw new ApiError(response.status, await readErrorMessage(response))
  }
  if (response.status === 204) {
    return undefined as T
  }
  return (await response.json()) as T
}

async function publicRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  if (!env.apiBaseUrl) {
    throw new Error('VITE_API_BASE_URL is not configured.')
  }

  const response = await trackColdStartRequest(
    fetch(`${env.apiBaseUrl.replace(/\/$/, '')}${path}`, init),
  )
  if (!response.ok) {
    throw new ApiError(response.status, await readErrorMessage(response))
  }
  return (await response.json()) as T
}

export function fetchCurrentProfile(options?: { signal?: AbortSignal }): Promise<Profile> {
  return authenticatedRequest<Profile>('/auth/me', { signal: options?.signal })
}

export function updateCurrentProfile(
  payload: ProfileUpdateInput,
): Promise<Profile> {
  return authenticatedRequest<Profile>('/auth/me/profile', {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export function fetchPublicRestaurants(options?: {
  vendorType?: import('@/types').VendorType
  limit?: number
  offset?: number
  signal?: AbortSignal
}): Promise<PublicRestaurant[]> {
  const params = new URLSearchParams()
  if (options?.vendorType !== undefined) {
    params.set('vendor_type', options.vendorType)
  }
  if (options?.limit !== undefined) {
    params.set('limit', String(options.limit))
  }
  if (options?.offset !== undefined) {
    params.set('offset', String(options.offset))
  }
  const query = params.toString()
  return publicRequest<PublicRestaurant[]>(
    query ? `/public/restaurants?${query}` : '/public/restaurants',
    { signal: options?.signal },
  )
}

export function fetchPublicRestaurant(
  slug: string,
  options?: { signal?: AbortSignal; cache?: RequestCache; includeUnavailable?: boolean },
): Promise<PublicRestaurantMenu> {
  const params = new URLSearchParams()
  if (options?.includeUnavailable) {
    params.set('include_unavailable', 'true')
  }
  const query = params.toString()
  const basePath = `/public/restaurants/${encodeURIComponent(slug)}`
  return publicRequest<PublicRestaurantMenu>(
    query ? `${basePath}?${query}` : basePath,
    {
      signal: options?.signal,
      ...(options?.cache ? { cache: options.cache } : {}),
    },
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

export function fetchMyOrders(
  options?: { limit?: number; offset?: number; signal?: AbortSignal },
): Promise<CustomerOrder[]> {
  const params = new URLSearchParams()
  if (options?.limit !== undefined) {
    params.set('limit', String(options.limit))
  }
  if (options?.offset !== undefined) {
    params.set('offset', String(options.offset))
  }
  const query = params.toString()
  return authenticatedRequest<CustomerOrder[]>(
    query ? `/orders/mine?${query}` : '/orders/mine',
    { signal: options?.signal },
  )
}

export function fetchOrder(
  orderId: string,
  options?: { signal?: AbortSignal },
): Promise<CustomerOrder> {
  return authenticatedRequest<CustomerOrder>(
    `/orders/${encodeURIComponent(orderId)}`,
    { signal: options?.signal },
  )
}

export function fetchMyOrderPickupCode(
  orderId: string,
  options?: { signal?: AbortSignal },
): Promise<CustomerPickupCode> {
  return authenticatedRequest<CustomerPickupCode>(
    `/orders/${encodeURIComponent(orderId)}/pickup-code`,
    { signal: options?.signal },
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
  options?: { signal?: AbortSignal },
): Promise<PaymentAttempt> {
  return authenticatedRequest<PaymentAttempt>(
    `/orders/${encodeURIComponent(orderId)}/payments/${encodeURIComponent(paymentId)}`,
    { signal: options?.signal },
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

export function fetchMyRestaurantApplications(options?: {
  signal?: AbortSignal
}): Promise<RestaurantApplication[]> {
  return authenticatedRequest<RestaurantApplication[]>('/restaurant-applications/mine', {
    signal: options?.signal,
  })
}

export function fetchAdminRestaurantApplications(options?: {
  status?: 'pending' | 'approved' | 'rejected'
  awaitingFssaiReview?: boolean
  limit?: number
  offset?: number
  signal?: AbortSignal
}): Promise<RestaurantApplication[]> {
  const params = new URLSearchParams()
  if (options?.awaitingFssaiReview) {
    params.set('awaiting_fssai_review', 'true')
  } else {
    params.set('status', options?.status ?? 'pending')
  }
  if (options?.limit !== undefined) {
    params.set('limit', String(options.limit))
  }
  if (options?.offset !== undefined) {
    params.set('offset', String(options.offset))
  }
  return authenticatedRequest<RestaurantApplication[]>(
    `/admin/restaurant-applications?${params.toString()}`,
    { signal: options?.signal },
  )
}

export function startOrResumeOnboarding(input: {
  invite_token: string
  preferred_language?: 'en' | 'hi'
}): Promise<RestaurantApplication> {
  return authenticatedRequest<RestaurantApplication>('/onboarding/start', {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

export function fetchMyOnboardingApplications(options?: {
  signal?: AbortSignal
}): Promise<RestaurantApplication[]> {
  return authenticatedRequest<RestaurantApplication[]>('/onboarding/mine', {
    signal: options?.signal,
  })
}

export function patchOnboardingApplication(
  restaurantId: string,
  input: OnboardingPatchInput,
): Promise<RestaurantApplication> {
  return authenticatedRequest<RestaurantApplication>(
    `/onboarding/${encodeURIComponent(restaurantId)}`,
    {
      method: 'PATCH',
      body: JSON.stringify(input),
    },
  )
}

export async function uploadOnboardingFssaiDocument(
  restaurantId: string,
  file: File,
): Promise<RestaurantApplication> {
  return authenticatedRequest<RestaurantApplication>(
    `/onboarding/${encodeURIComponent(restaurantId)}/documents/fssai`,
    {
      method: 'POST',
      headers: {
        'Content-Type': file.type || 'application/octet-stream',
      },
      body: file,
    },
  )
}

export function createAdminVendorInvite(input: {
  vendor_type_hint?: VendorType | null
  expires_in_hours?: number
}): Promise<VendorInviteCreated> {
  return authenticatedRequest<VendorInviteCreated>('/admin/vendor-invites', {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

export function fetchAdminVendorInvites(options?: {
  signal?: AbortSignal
}): Promise<VendorInviteSummary[]> {
  return authenticatedRequest<VendorInviteSummary[]>('/admin/vendor-invites', {
    signal: options?.signal,
  })
}

export function reviewAdminApplicationFssai(
  restaurantId: string,
  fssaiStatus: 'help_in_progress' | 'verified' | 'rejected',
  note?: string,
): Promise<RestaurantApplication> {
  return authenticatedRequest<RestaurantApplication>(
    `/admin/restaurant-applications/${encodeURIComponent(restaurantId)}/fssai`,
    {
      method: 'POST',
      body: JSON.stringify({ fssai_status: fssaiStatus, note }),
    },
  )
}

export function fetchAdminApplicationFssaiDocumentUrl(
  restaurantId: string,
): Promise<{ signed_url: string; expires_in_seconds: number }> {
  return authenticatedRequest<{ signed_url: string; expires_in_seconds: number }>(
    `/admin/restaurant-applications/${encodeURIComponent(restaurantId)}/fssai-document`,
  )
}

export function decideRestaurantApplication(
  restaurantId: string,
  decision: 'approve' | 'reject',
  options?: { verifiedVendorType?: 'shop' | 'restaurant' | 'street_food' },
): Promise<RestaurantApplication> {
  const hasVerifiedVendorType =
    decision === 'approve' && options?.verifiedVendorType !== undefined
  return authenticatedRequest<RestaurantApplication>(
    `/admin/restaurant-applications/${encodeURIComponent(restaurantId)}/${decision}`,
    hasVerifiedVendorType
      ? {
          method: 'POST',
          body: JSON.stringify({ verified_vendor_type: options.verifiedVendorType }),
        }
      : { method: 'POST' },
  )
}

export function uploadApprovedVendorFssaiDocument(
  restaurantId: string,
  file: File,
): Promise<RestaurantProfile> {
  return authenticatedRequest<RestaurantProfile>(
    `/restaurants/${encodeURIComponent(restaurantId)}/fssai/document`,
    {
      method: 'POST',
      headers: {
        'Content-Type': file.type || 'application/octet-stream',
      },
      body: file,
    },
  )
}

export function submitApprovedVendorFssai(
  restaurantId: string,
  input: {
    fssai_mode: 'fssai_number' | 'street_vending_cert' | 'help_apply'
    fssai_number?: string
    fssai_holder_name?: string
  },
): Promise<RestaurantProfile> {
  return authenticatedRequest<RestaurantProfile>(
    `/restaurants/${encodeURIComponent(restaurantId)}/fssai`,
    {
      method: 'POST',
      body: JSON.stringify(input),
    },
  )
}

export function fetchMyRestaurants(options?: {
  signal?: AbortSignal
}): Promise<RestaurantMembership[]> {
  return authenticatedRequest<RestaurantMembership[]>('/restaurants/mine', {
    signal: options?.signal,
  })
}

export function fetchMyRestaurantSummaries(options?: {
  signal?: AbortSignal
}): Promise<RestaurantDashboardSummary[]> {
  return authenticatedRequest<RestaurantDashboardSummary[]>('/restaurants/mine/summary', {
    signal: options?.signal,
  })
}

export function fetchAdminOverview(options?: {
  signal?: AbortSignal
}): Promise<AdminOverview> {
  return authenticatedRequest<AdminOverview>('/admin/overview', {
    signal: options?.signal,
  })
}

export function fetchAdminRestaurants(options?: {
  status?: RestaurantStatus
  search?: string
  limit?: number
  offset?: number
  signal?: AbortSignal
}): Promise<AdminRestaurantSummary[]> {
  const params = new URLSearchParams()
  if (options?.status !== undefined) {
    params.set('status', options.status)
  }
  if (options?.search?.trim()) {
    params.set('search', options.search.trim())
  }
  if (options?.limit !== undefined) {
    params.set('limit', String(options.limit))
  }
  if (options?.offset !== undefined) {
    params.set('offset', String(options.offset))
  }
  const query = params.toString()
  return authenticatedRequest<AdminRestaurantSummary[]>(
    query ? `/admin/restaurants?${query}` : '/admin/restaurants',
    { signal: options?.signal },
  )
}

export function suspendAdminRestaurant(
  restaurantId: string,
): Promise<AdminRestaurantSummary> {
  return authenticatedRequest<AdminRestaurantSummary>(
    `/admin/restaurants/${encodeURIComponent(restaurantId)}/suspend`,
    { method: 'POST' },
  )
}

export function reactivateAdminRestaurant(
  restaurantId: string,
): Promise<AdminRestaurantSummary> {
  return authenticatedRequest<AdminRestaurantSummary>(
    `/admin/restaurants/${encodeURIComponent(restaurantId)}/reactivate`,
    { method: 'POST' },
  )
}

export function verifyAdminRestaurantVendorType(
  restaurantId: string,
  verifiedVendorType: 'shop' | 'restaurant' | 'street_food',
): Promise<AdminRestaurantSummary> {
  return authenticatedRequest<AdminRestaurantSummary>(
    `/admin/restaurants/${encodeURIComponent(restaurantId)}/verify-vendor-type`,
    {
      method: 'POST',
      body: JSON.stringify({ verified_vendor_type: verifiedVendorType }),
    },
  )
}

export function fetchAdminOrders(options?: {
  orderStatus?: OrderStatus
  paymentStatus?: PaymentStatus
  restaurantId?: string
  search?: string
  limit?: number
  offset?: number
  signal?: AbortSignal
}): Promise<AdminOrderSummary[]> {
  const params = new URLSearchParams()
  if (options?.orderStatus !== undefined) {
    params.set('order_status', options.orderStatus)
  }
  if (options?.paymentStatus !== undefined) {
    params.set('payment_status', options.paymentStatus)
  }
  if (options?.restaurantId !== undefined) {
    params.set('restaurant_id', options.restaurantId)
  }
  if (options?.search?.trim()) {
    params.set('search', options.search.trim())
  }
  if (options?.limit !== undefined) {
    params.set('limit', String(options.limit))
  }
  if (options?.offset !== undefined) {
    params.set('offset', String(options.offset))
  }
  const query = params.toString()
  return authenticatedRequest<AdminOrderSummary[]>(
    query ? `/admin/orders?${query}` : '/admin/orders',
    { signal: options?.signal },
  )
}

export function fetchAdminRefundsAndCommissions(options?: {
  refundStatus?: 'pending' | 'processed' | 'failed' | 'reconciliation_required'
  limit?: number
  offset?: number
  signal?: AbortSignal
}): Promise<AdminRefundsAndCommissionsResponse> {
  const params = new URLSearchParams()
  if (options?.refundStatus !== undefined) {
    params.set('refund_status', options.refundStatus)
  }
  if (options?.limit !== undefined) {
    params.set('limit', String(options.limit))
  }
  if (options?.offset !== undefined) {
    params.set('offset', String(options.offset))
  }
  const query = params.toString()
  return authenticatedRequest<AdminRefundsAndCommissionsResponse>(
    query ? `/admin/refunds-and-commissions?${query}` : '/admin/refunds-and-commissions',
    { signal: options?.signal },
  )
}

export function createAdminManualRefund(
  orderId: string,
  reason: string,
): Promise<AdminManualRefundResponse> {
  return authenticatedRequest<AdminManualRefundResponse>(
    `/admin/orders/${encodeURIComponent(orderId)}/refund`,
    { method: 'POST', body: JSON.stringify({ reason }) },
  )
}

export function retryAdminRefund(
  refundId: string,
): Promise<AdminManualRefundResponse> {
  return authenticatedRequest<AdminManualRefundResponse>(
    `/admin/refunds/${encodeURIComponent(refundId)}/retry`,
    { method: 'POST' },
  )
}

export function fetchAdminCustomers(options?: {
  status?: 'all' | 'active' | 'disabled'
  search?: string
  limit?: number
  offset?: number
  signal?: AbortSignal
}): Promise<AdminCustomerSummary[]> {
  const params = new URLSearchParams()
  if (options?.status !== undefined) {
    params.set('status', options.status)
  }
  if (options?.search?.trim()) {
    params.set('search', options.search.trim())
  }
  if (options?.limit !== undefined) {
    params.set('limit', String(options.limit))
  }
  if (options?.offset !== undefined) {
    params.set('offset', String(options.offset))
  }
  const query = params.toString()
  return authenticatedRequest<AdminCustomerSummary[]>(
    query ? `/admin/customers?${query}` : '/admin/customers',
    { signal: options?.signal },
  )
}

export function fetchAdminAudit(options?: {
  category?: AdminAuditCategory
  actionType?: string
  targetType?: AdminAuditTargetType
  actorId?: string
  search?: string
  dateFrom?: string
  dateTo?: string
  limit?: number
  offset?: number
  signal?: AbortSignal
}): Promise<AdminAuditResponse> {
  const params = new URLSearchParams()
  if (options?.category !== undefined) {
    params.set('category', options.category)
  }
  if (options?.actionType?.trim()) {
    params.set('action_type', options.actionType.trim())
  }
  if (options?.targetType !== undefined) {
    params.set('target_type', options.targetType)
  }
  if (options?.actorId?.trim()) {
    params.set('actor_id', options.actorId.trim())
  }
  if (options?.search?.trim()) {
    params.set('search', options.search.trim())
  }
  if (options?.dateFrom) {
    params.set('date_from', options.dateFrom)
  }
  if (options?.dateTo) {
    params.set('date_to', options.dateTo)
  }
  if (options?.limit !== undefined) {
    params.set('limit', String(options.limit))
  }
  if (options?.offset !== undefined) {
    params.set('offset', String(options.offset))
  }
  const query = params.toString()
  return authenticatedRequest<AdminAuditResponse>(
    query ? `/admin/audit?${query}` : '/admin/audit',
    { signal: options?.signal },
  )
}

export function fetchRestaurant(
  restaurantId: string,
  options?: { signal?: AbortSignal },
): Promise<RestaurantProfile> {
  return authenticatedRequest<RestaurantProfile>(
    `/restaurants/${encodeURIComponent(restaurantId)}`,
    { signal: options?.signal },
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
  options?: { signal?: AbortSignal },
): Promise<MenuCategory[]> {
  return authenticatedRequest<MenuCategory[]>(
    `/restaurants/${encodeURIComponent(restaurantId)}/menu/categories`,
    { signal: options?.signal },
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
  options?: {
    reassignToCategoryId?: string | null
    uncategorizeItems?: boolean
  },
): Promise<void> {
  const params = new URLSearchParams()
  if (options?.reassignToCategoryId) {
    params.set('reassign_to_category_id', options.reassignToCategoryId)
  } else if (options?.uncategorizeItems) {
    params.set('uncategorize_items', 'true')
  }
  const suffix = params.toString() ? `?${params.toString()}` : ''
  return authenticatedRequest<void>(
    `/restaurants/${encodeURIComponent(restaurantId)}/menu/categories/${encodeURIComponent(categoryId)}${suffix}`,
    { method: 'DELETE' },
  )
}

export function fetchRestaurantMenuItems(
  restaurantId: string,
  options?: { signal?: AbortSignal },
): Promise<RestaurantMenuItem[]> {
  return authenticatedRequest<RestaurantMenuItem[]>(
    `/restaurants/${encodeURIComponent(restaurantId)}/menu/items`,
    { signal: options?.signal },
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

export type MenuItemImageUploadResult = {
  image_url: string
  object_path: string
}

export function uploadRestaurantMenuImage(
  restaurantId: string,
  file: File,
): Promise<MenuItemImageUploadResult> {
  return authenticatedRequest<MenuItemImageUploadResult>(
    `/restaurants/${encodeURIComponent(restaurantId)}/menu/images`,
    {
      method: 'POST',
      headers: {
        'Content-Type': file.type || 'application/octet-stream',
      },
      body: file,
    },
  )
}

export function deleteUnusedRestaurantMenuImage(
  restaurantId: string,
  objectPath: string,
): Promise<void> {
  const params = new URLSearchParams({ object_path: objectPath })
  return authenticatedRequest<void>(
    `/restaurants/${encodeURIComponent(restaurantId)}/menu/images?${params.toString()}`,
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

export function fetchRestaurantOrders(
  restaurantId: string,
  options?: {
    limit?: number
    offset?: number
    orderStatus?: OrderStatus
    signal?: AbortSignal
  },
): Promise<RestaurantOrder[]> {
  const params = new URLSearchParams()
  if (options?.limit !== undefined) {
    params.set('limit', String(options.limit))
  }
  if (options?.offset !== undefined) {
    params.set('offset', String(options.offset))
  }
  if (options?.orderStatus !== undefined) {
    params.set('order_status', options.orderStatus)
  }
  const query = params.toString()
  return authenticatedRequest<RestaurantOrder[]>(
    query
      ? `/restaurants/${encodeURIComponent(restaurantId)}/orders?${query}`
      : `/restaurants/${encodeURIComponent(restaurantId)}/orders`,
    { signal: options?.signal },
  )
}

export function fetchRestaurantOrder(
  restaurantId: string,
  orderId: string,
  options?: { signal?: AbortSignal },
): Promise<RestaurantOrder> {
  return authenticatedRequest<RestaurantOrder>(
    `/restaurants/${encodeURIComponent(restaurantId)}/orders/${encodeURIComponent(orderId)}`,
    { signal: options?.signal },
  )
}

export function acceptRestaurantOrder(
  restaurantId: string,
  orderId: string,
): Promise<RestaurantOrder> {
  return authenticatedRequest<RestaurantOrder>(
    `/restaurants/${encodeURIComponent(restaurantId)}/orders/${encodeURIComponent(orderId)}/accept`,
    { method: 'POST' },
  )
}

export function prepareRestaurantOrder(
  restaurantId: string,
  orderId: string,
): Promise<RestaurantOrder> {
  return authenticatedRequest<RestaurantOrder>(
    `/restaurants/${encodeURIComponent(restaurantId)}/orders/${encodeURIComponent(orderId)}/preparing`,
    { method: 'POST' },
  )
}

export function readyRestaurantOrder(
  restaurantId: string,
  orderId: string,
): Promise<RestaurantOrder> {
  return authenticatedRequest<RestaurantOrder>(
    `/restaurants/${encodeURIComponent(restaurantId)}/orders/${encodeURIComponent(orderId)}/ready`,
    { method: 'POST' },
  )
}

export function rejectRestaurantOrder(
  restaurantId: string,
  orderId: string,
  reason: string,
): Promise<RestaurantOrder> {
  return authenticatedRequest<RestaurantOrder>(
    `/restaurants/${encodeURIComponent(restaurantId)}/orders/${encodeURIComponent(orderId)}/reject`,
    { method: 'POST', body: JSON.stringify({ reason }) },
  )
}

export function verifyRestaurantOrderPickup(
  restaurantId: string,
  orderId: string,
  pickupCode: string,
): Promise<RestaurantOrder> {
  return authenticatedRequest<RestaurantOrder>(
    `/restaurants/${encodeURIComponent(restaurantId)}/orders/${encodeURIComponent(orderId)}/verify-pickup`,
    { method: 'POST', body: JSON.stringify({ pickup_code: pickupCode }) },
  )
}

export function completeRestaurantOrderPickup(
  restaurantId: string,
  orderId: string,
): Promise<RestaurantOrder> {
  return authenticatedRequest<RestaurantOrder>(
    `/restaurants/${encodeURIComponent(restaurantId)}/orders/${encodeURIComponent(orderId)}/complete-pickup`,
    { method: 'POST', body: JSON.stringify({}) },
  )
}

export function completeRestaurantOrderWithoutOtp(
  restaurantId: string,
  orderId: string,
  reason: string,
): Promise<RestaurantOrder> {
  return authenticatedRequest<RestaurantOrder>(
    `/restaurants/${encodeURIComponent(restaurantId)}/orders/${encodeURIComponent(orderId)}/complete-without-otp`,
    { method: 'POST', body: JSON.stringify({ reason }) },
  )
}

export function reissueRestaurantOrderPickupCode(
  restaurantId: string,
  orderId: string,
): Promise<RestaurantOrder> {
  return authenticatedRequest<RestaurantOrder>(
    `/restaurants/${encodeURIComponent(restaurantId)}/orders/${encodeURIComponent(orderId)}/reissue-pickup-code`,
    { method: 'POST' },
  )
}

export function fetchPushStatus(options?: { signal?: AbortSignal }): Promise<PushStatus> {
  return authenticatedRequest<PushStatus>('/push/status', { signal: options?.signal })
}

export function registerPushSubscription(
  payload: PushSubscriptionRegistration,
): Promise<PushSubscriptionSummary> {
  return authenticatedRequest<PushSubscriptionSummary>('/push/subscriptions', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function revokePushSubscriptions(options: {
  endpoint?: string
  all?: boolean
}): Promise<{ revoked_count: number }> {
  return authenticatedRequest<{ revoked_count: number }>('/push/subscriptions', {
    method: 'DELETE',
    body: JSON.stringify({
      endpoint: options.endpoint ?? null,
      all: Boolean(options.all),
    }),
  })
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

export function fetchVendorEarningsSummary(
  restaurantId: string,
  options?: { signal?: AbortSignal },
): Promise<import('@/types').VendorEarningsSummary> {
  return authenticatedRequest(
    `/restaurants/${encodeURIComponent(restaurantId)}/earnings/summary`,
    { signal: options?.signal },
  )
}

export function fetchVendorEarningsLedger(
  restaurantId: string,
  options?: {
    filter?: import('@/types').VendorLedgerFilter
    limit?: number
    offset?: number
    signal?: AbortSignal
  },
): Promise<import('@/types').VendorLedgerHistoryResponse> {
  const params = new URLSearchParams()
  if (options?.filter) params.set('filter', options.filter)
  if (options?.limit !== undefined) params.set('limit', String(options.limit))
  if (options?.offset !== undefined) params.set('offset', String(options.offset))
  const q = params.toString()
  return authenticatedRequest(
    `/restaurants/${encodeURIComponent(restaurantId)}/earnings/ledger${q ? `?${q}` : ''}`,
    { signal: options?.signal },
  )
}

export function fetchVendorPayouts(
  restaurantId: string,
  options?: { limit?: number; offset?: number; signal?: AbortSignal },
): Promise<import('@/types').VendorPayoutBatchSummary[]> {
  const params = new URLSearchParams()
  if (options?.limit !== undefined) params.set('limit', String(options.limit))
  if (options?.offset !== undefined) params.set('offset', String(options.offset))
  const q = params.toString()
  return authenticatedRequest(
    `/restaurants/${encodeURIComponent(restaurantId)}/payouts${q ? `?${q}` : ''}`,
    { signal: options?.signal },
  )
}

export function fetchVendorPayoutDetail(
  restaurantId: string,
  batchId: string,
  options?: { signal?: AbortSignal },
): Promise<import('@/types').VendorPayoutBatchDetail> {
  return authenticatedRequest(
    `/restaurants/${encodeURIComponent(restaurantId)}/payouts/${encodeURIComponent(batchId)}`,
    { signal: options?.signal },
  )
}

export function fetchAdminPayoutOverview(options?: {
  signal?: AbortSignal
}): Promise<import('@/types').AdminPayoutOverview> {
  return authenticatedRequest('/admin/payouts/overview', {
    signal: options?.signal,
  })
}

export function fetchAdminVendorPayoutPreview(
  restaurantId: string,
  options?: { signal?: AbortSignal },
): Promise<import('@/types').AdminVendorPreviewResponse> {
  return authenticatedRequest(
    `/admin/payouts/vendors/${encodeURIComponent(restaurantId)}/preview`,
    { signal: options?.signal },
  )
}

export function createAdminPayoutBatch(
  payload: {
    restaurant_id: string
    initial_status?: 'draft' | 'pending_payment'
    admin_note?: string | null
  },
  idempotencyKey: string,
): Promise<import('@/types').AdminPayoutBatchDetail> {
  return authenticatedRequest('/admin/payouts/batches', {
    method: 'POST',
    headers: { 'Idempotency-Key': idempotencyKey },
    body: JSON.stringify(payload),
  })
}

export function fetchAdminPayoutBatches(options?: {
  status?: import('@/types').PayoutBatchStatus
  restaurantId?: string
  limit?: number
  offset?: number
  signal?: AbortSignal
}): Promise<import('@/types').AdminPayoutBatchSummary[]> {
  const params = new URLSearchParams()
  if (options?.status) params.set('status', options.status)
  if (options?.restaurantId) params.set('restaurant_id', options.restaurantId)
  if (options?.limit !== undefined) params.set('limit', String(options.limit))
  if (options?.offset !== undefined) params.set('offset', String(options.offset))
  const q = params.toString()
  return authenticatedRequest(`/admin/payouts/batches${q ? `?${q}` : ''}`, {
    signal: options?.signal,
  })
}

export function fetchAdminPayoutBatchDetail(
  batchId: string,
  options?: { signal?: AbortSignal },
): Promise<import('@/types').AdminPayoutBatchDetail> {
  return authenticatedRequest(
    `/admin/payouts/batches/${encodeURIComponent(batchId)}`,
    { signal: options?.signal },
  )
}

export function confirmAdminPayoutBatchPayment(
  batchId: string,
  payload: {
    payment_method: import('@/types').PayoutPaymentMethod
    payment_reference: string
    paid_at: string
    admin_note?: string | null
  },
): Promise<import('@/types').AdminPayoutBatchDetail> {
  return authenticatedRequest(
    `/admin/payouts/batches/${encodeURIComponent(batchId)}/confirm-payment`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  )
}

export function cancelAdminPayoutBatch(
  batchId: string,
  reason: string,
): Promise<import('@/types').AdminPayoutBatchDetail> {
  return authenticatedRequest(
    `/admin/payouts/batches/${encodeURIComponent(batchId)}/cancel`,
    {
      method: 'POST',
      body: JSON.stringify({ reason }),
    },
  )
}

export function failAdminPayoutBatch(
  batchId: string,
  reason: string,
): Promise<import('@/types').AdminPayoutBatchDetail> {
  return authenticatedRequest(
    `/admin/payouts/batches/${encodeURIComponent(batchId)}/fail`,
    {
      method: 'POST',
      body: JSON.stringify({ reason }),
    },
  )
}

export function fetchAdminPayoutAuditLogs(options?: {
  restaurantId?: string
  limit?: number
  offset?: number
  signal?: AbortSignal
}): Promise<import('@/types').AdminPayoutAuditLogItem[]> {
  const params = new URLSearchParams()
  if (options?.restaurantId) params.set('restaurant_id', options.restaurantId)
  if (options?.limit !== undefined) params.set('limit', String(options.limit))
  if (options?.offset !== undefined) params.set('offset', String(options.offset))
  const q = params.toString()
  return authenticatedRequest(`/admin/payouts/audit-logs${q ? `?${q}` : ''}`, {
    signal: options?.signal,
  })
}
