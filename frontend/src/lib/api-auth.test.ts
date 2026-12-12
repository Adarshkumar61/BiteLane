import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, fetchCurrentProfile } from '@/lib/api'

const mocks = vi.hoisted(() => ({
  getSession: vi.fn(),
  refreshSession: vi.fn(),
}))

vi.mock('@/lib/env', () => ({
  env: {
    apiBaseUrl: 'http://localhost:8000',
    supabaseUrl: 'https://example.supabase.co',
    supabaseKey: 'sb_publishable_test',
    vapidPublicKey: '',
  },
}))

vi.mock('@/lib/supabase', () => ({
  supabase: {
    auth: {
      getSession: mocks.getSession,
      refreshSession: mocks.refreshSession,
    },
  },
}))

describe('authenticatedRequest token refresh and error classification', () => {
  const fetchMock = vi.fn()

  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.clearAllMocks()
  })

  it('refreshes the session once when /auth/me returns 401 and retries with the new token', async () => {
    mocks.getSession.mockResolvedValue({
      data: { session: { access_token: 'expired-token' } },
      error: null,
    })
    mocks.refreshSession.mockResolvedValueOnce({
      data: { session: { access_token: 'fresh-token' } },
      error: null,
    })

    fetchMock
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: 'Invalid or expired access token' }), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            id: 'user-1',
            full_name: 'Asha Rao',
            email: 'asha@example.com',
            phone: '+919876543210',
            phone_verified: false,
            verified_phone: null,
            phone_verified_at: null,
            default_location_type: 'campus',
            default_location: 'Main Gate',
            profile_completed: true,
            profile_completed_at: '2026-12-06T09:05:00.000Z',
            has_restaurant_access: false,
            role: 'customer',
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          },
        ),
      )

    const profile = await fetchCurrentProfile()
    expect(profile.id).toBe('user-1')
    expect(mocks.refreshSession).toHaveBeenCalledOnce()
    expect(fetchMock).toHaveBeenCalledTimes(2)
    const retryInit = fetchMock.mock.calls[1]?.[1] as RequestInit
    expect(new Headers(retryInit.headers).get('Authorization')).toBe('Bearer fresh-token')
  })

  it('throws recoverable 503 ApiError without calling refreshSession when backend DB is unavailable', async () => {
    mocks.getSession.mockResolvedValueOnce({
      data: { session: { access_token: 'valid-token' } },
      error: null,
    })
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: 'Service temporarily unavailable.' }), {
        status: 503,
        headers: { 'Content-Type': 'application/json' },
      }),
    )

    await expect(fetchCurrentProfile()).rejects.toMatchObject({
      name: 'ApiError',
      status: 503,
      message: 'BiteLane is temporarily unavailable. Wait a moment and try again.',
    } satisfies Partial<ApiError>)
    expect(mocks.refreshSession).not.toHaveBeenCalled()
  })
})
