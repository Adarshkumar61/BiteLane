import { act, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AppShell } from '@/components/layout/AppShell'
import { AuthContext, type AuthContextValue } from '@/auth/AuthContext'
import { getMissingFrontendEnvVars } from '@/lib/env'
import { useBackendWakeStore } from '@/stores/backend-wake-store'

function makeUnauthValue(): AuthContextValue {
  return {
    session: null,
    loading: false,
    isConfigured: true,
    initializationError: null,
    signInWithGoogle: vi.fn().mockResolvedValue(undefined),
    signOut: vi.fn().mockResolvedValue(undefined),
  }
}

describe('Phase 2 hosting readiness', () => {
  afterEach(() => {
    useBackendWakeStore.getState().reset()
  })

  it('checks required frontend environment variables', () => {
    expect(
      getMissingFrontendEnvVars({
        apiBaseUrl: '',
        supabaseUrl: '',
        supabaseKey: '',
        vapidPublicKey: '',
      }),
    ).toEqual([
      'VITE_API_BASE_URL',
      'VITE_SUPABASE_URL',
      'VITE_SUPABASE_PUBLISHABLE_KEY',
      'VITE_VAPID_PUBLIC_KEY',
    ])

    expect(
      getMissingFrontendEnvVars({
        apiBaseUrl: 'https://bitelane-api.onrender.com',
        supabaseUrl: 'https://example.supabase.co',
        supabaseKey: 'sb_publishable_test',
        vapidPublicKey: 'BTestKey',
      }),
    ).toEqual([])
  })

  it('shows Render cold-start waking banner when backend request is slow', () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthContext.Provider value={makeUnauthValue()}>
          <MemoryRouter>
            <AppShell>
              <div>Page content</div>
            </AppShell>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    expect(screen.queryByText(/Waking up BiteLane server/i)).not.toBeInTheDocument()

    act(() => {
      useBackendWakeStore.getState().setWaking(true)
    })

    expect(screen.getByText(/Waking up BiteLane server/i)).toBeInTheDocument()
  })
})
