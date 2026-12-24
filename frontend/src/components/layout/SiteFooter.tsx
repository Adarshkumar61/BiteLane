import { useQuery } from '@tanstack/react-query'
import { UtensilsCrossed } from 'lucide-react'
import { Link } from 'react-router-dom'
import { Container } from '@/components/ui/Container'
import { fetchHealth } from '@/lib/api'
import { env } from '@/lib/env'

export function SiteFooter() {
  const healthQuery = useQuery({
    queryKey: ['health'],
    queryFn: fetchHealth,
    enabled: Boolean(env.apiBaseUrl),
    retry: false,
    staleTime: 30_000,
  })

  let apiLabel = 'API not configured'
  if (env.apiBaseUrl && healthQuery.isPending) {
    apiLabel = 'Checking API…'
  } else if (healthQuery.isSuccess) {
    apiLabel = `API ${healthQuery.data.status} · v${healthQuery.data.version}`
  } else if (healthQuery.isError) {
    apiLabel = 'API unreachable'
  }

  return (
    <footer className="border-t border-line bg-ink text-paper">
      <Container className="flex flex-col gap-6 py-10 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <div className="flex items-center gap-2">
            <UtensilsCrossed size={18} aria-hidden />
            <span className="font-display text-lg">BiteLane</span>
          </div>
          <p className="mt-3 max-w-sm text-sm text-paper/70">
            Campus food marketplace. Customer, restaurant, and admin interfaces share
            one application. Privileged operations run on the BiteLane API.
          </p>
        </div>
        <div className="flex flex-col items-start gap-2 sm:items-end">
          <Link
            to="/partner/apply"
            className="text-sm font-semibold text-paper underline underline-offset-4 hover:text-paper/80"
          >
            Register your Shop / Restaurant
          </Link>
          <p className="text-xs tracking-wide text-paper/55 uppercase">{apiLabel}</p>
        </div>
      </Container>
    </footer>
  )
}
