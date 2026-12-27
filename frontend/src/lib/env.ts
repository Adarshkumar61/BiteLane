export const env = {
  apiBaseUrl: (import.meta.env.VITE_API_BASE_URL ?? '').trim(),
  supabaseUrl: (import.meta.env.VITE_SUPABASE_URL ?? '').trim(),
  supabaseKey: (
    import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY ||
    import.meta.env.VITE_SUPABASE_ANON_KEY ||
    ''
  ).trim(),
  vapidPublicKey: (import.meta.env.VITE_VAPID_PUBLIC_KEY ?? '').trim(),
}

export function getMissingFrontendEnvVars(
  target: Pick<
    typeof env,
    'apiBaseUrl' | 'supabaseUrl' | 'supabaseKey' | 'vapidPublicKey'
  > = env,
): string[] {
  const missing: string[] = []
  if (!target.apiBaseUrl) missing.push('VITE_API_BASE_URL')
  if (!target.supabaseUrl) missing.push('VITE_SUPABASE_URL')
  if (!target.supabaseKey) missing.push('VITE_SUPABASE_PUBLISHABLE_KEY')
  if (!target.vapidPublicKey) missing.push('VITE_VAPID_PUBLIC_KEY')
  return missing
}
