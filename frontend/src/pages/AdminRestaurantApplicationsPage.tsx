import { useEffect, useState } from 'react'
import { AppShell } from '@/components/layout/AppShell'
import { Button } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import {
  decideRestaurantApplication,
  fetchAdminRestaurantApplications,
} from '@/lib/api'
import type { RestaurantApplication } from '@/types'

export function AdminRestaurantApplicationsPage() {
  const [applications, setApplications] = useState<RestaurantApplication[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loaded, setLoaded] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [activeDecision, setActiveDecision] = useState<string | null>(null)

  useEffect(() => {
    let active = true
    void fetchAdminRestaurantApplications()
      .then((results) => {
        if (active) {
          setApplications(results)
        }
      })
      .catch((caught: unknown) => {
        if (active) {
          setError(
            caught instanceof Error
              ? caught.message
              : 'Could not load restaurant applications.',
          )
        }
      })
      .finally(() => {
        if (active) {
          setLoaded(true)
        }
      })
    return () => {
      active = false
    }
  }, [])

  async function decide(
    application: RestaurantApplication,
    decision: 'approve' | 'reject',
  ) {
    const action = decision === 'approve' ? 'Approve' : 'Reject'
    if (!window.confirm(`${action} the application for ${application.name}?`)) {
      return
    }

    setActiveDecision(application.id)
    setError(null)
    setMessage(null)
    try {
      await decideRestaurantApplication(application.id, decision)
      setApplications((current) =>
        current?.filter((item) => item.id !== application.id) ?? [],
      )
      setMessage(`${application.name} was ${decision === 'approve' ? 'approved' : 'rejected'}.`)
      try {
        setApplications(await fetchAdminRestaurantApplications())
      } catch (caught: unknown) {
        setError(
          caught instanceof Error
            ? `The decision was saved, but the application list could not be refreshed: ${caught.message}`
            : 'The decision was saved, but the application list could not be refreshed.',
        )
      }
    } catch (caught: unknown) {
      setError(
        caught instanceof Error
          ? caught.message
          : 'The application decision could not be saved.',
      )
    } finally {
      setActiveDecision(null)
    }
  }

  const loading = !loaded

  return (
    <AppShell>
      <Container className="max-w-4xl py-16">
        <h1 className="font-display text-3xl font-semibold">
          Restaurant applications
        </h1>
        <p className="mt-2 text-ink-muted">Pending applications for review.</p>
        {message ? <p className="mt-5 text-sm text-sage" role="status">{message}</p> : null}
        {error ? <p className="mt-5 text-sm text-red-700" role="alert">{error}</p> : null}
        {loading ? (
          <p className="mt-8 text-ink-muted" role="status">Loading applications…</p>
        ) : applications?.length === 0 ? (
          <p className="mt-8 text-ink-muted">There are no pending applications.</p>
        ) : (
          <ul className="mt-8 space-y-5">
            {applications?.map((application) => (
              <li
                className="space-y-4 rounded-2xl border border-line bg-card p-6"
                key={application.id}
              >
                <div>
                  <h2 className="font-display text-xl font-semibold">
                    {application.name}
                  </h2>
                  {application.description ? (
                    <p className="mt-2 text-ink-muted">{application.description}</p>
                  ) : null}
                  {application.address ? (
                    <p className="mt-2 text-sm">Address: {application.address}</p>
                  ) : null}
                  {application.phone ? (
                    <p className="mt-1 text-sm">Phone: {application.phone}</p>
                  ) : null}
                </div>
                <div className="flex flex-wrap gap-3">
                  <Button
                    disabled={activeDecision !== null}
                    onClick={() => void decide(application, 'approve')}
                  >
                    {activeDecision === application.id ? 'Saving…' : 'Approve'}
                  </Button>
                  <Button
                    variant="ghost"
                    disabled={activeDecision !== null}
                    onClick={() => void decide(application, 'reject')}
                  >
                    Reject
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Container>
    </AppShell>
  )
}
