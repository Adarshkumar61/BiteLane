import { env } from '@/lib/env'

export type HealthResponse = {
  status: string
  service: string
  environment: string
  version: string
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
