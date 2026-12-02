import { env } from '@/lib/env'
import { supabase } from '@/lib/supabase'
import type {
  Profile,
  RestaurantApplication,
  RestaurantApplicationInput,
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
      return 'The requested application could not be found.'
    case 409:
      return 'This application conflicts with an existing record. Check the details and try again.'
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
  return (await response.json()) as T
}

export function fetchCurrentProfile(): Promise<Profile> {
  return authenticatedRequest<Profile>('/auth/me')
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
