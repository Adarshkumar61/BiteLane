import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useOptionalAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { ApplicationsListSkeleton } from '@/components/ui/Skeleton'
import {
  decideRestaurantApplication,
  fetchAdminRestaurantApplications,
} from '@/lib/api'
import type { RestaurantApplication } from '@/types'

type ApplicationFilterStatus = 'pending' | 'approved' | 'rejected'

const APPLICATIONS_PAGE_SIZE = 50
const STATUS_FILTERS: Array<{ value: ApplicationFilterStatus; label: string }> = [
  { value: 'pending', label: 'Pending' },
  { value: 'approved', label: 'Approved' },
  { value: 'rejected', label: 'Rejected' },
]

export function AdminRestaurantApplicationsPage() {
  const auth = useOptionalAuth()
  const userId = auth?.session?.user.id ?? 'anonymous'
  const queryClient = useQueryClient()
  const [statusFilter, setStatusFilter] = useState<ApplicationFilterStatus>('pending')
  const [pageOffset, setPageOffset] = useState(0)
  const [message, setMessage] = useState<string | null>(null)
  const [activeDecisionId, setActiveDecisionId] = useState<string | null>(null)
  const [verifiedVendorTypes, setVerifiedVendorTypes] = useState<
    Record<string, 'shop' | 'restaurant' | 'street_food'>
  >({})

  const applicationsQuery = useQuery({
    queryKey: [
      'admin-restaurant-applications',
      userId,
      statusFilter,
      pageOffset,
    ],
    queryFn: ({ signal }) =>
      fetchAdminRestaurantApplications({
        status: statusFilter,
        limit: APPLICATIONS_PAGE_SIZE,
        offset: pageOffset,
        signal,
      }),
    retry: false,
  })

  const decisionMutation = useMutation({
    mutationFn: ({
      applicationId,
      decision,
      verifiedVendorType,
    }: {
      applicationId: string
      decision: 'approve' | 'reject'
      verifiedVendorType?: 'shop' | 'restaurant' | 'street_food'
    }) =>
      decideRestaurantApplication(applicationId, decision, {
        verifiedVendorType,
      }),
    onSuccess: async (_updated, variables) => {
      setMessage(
        `${variables.applicationId ? 'Application' : 'Record'} ${
          variables.decision === 'approve' ? 'approved' : 'rejected'
        }.`,
      )
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: ['admin-restaurant-applications', userId],
        }),
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'restaurants'] }),
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'overview'] }),
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'audit'] }),
      ])
    },
    onSettled: () => {
      setActiveDecisionId(null)
    },
  })

  function decide(
    application: RestaurantApplication,
    decision: 'approve' | 'reject',
  ) {
    if (decisionMutation.isPending) {
      return
    }
    const action = decision === 'approve' ? 'Approve' : 'Reject'
    if (!window.confirm(`${action} the application for ${application.name}?`)) {
      return
    }
    setMessage(null)
    setActiveDecisionId(application.id)
    const verifiedVendorType =
      decision === 'approve'
        ? (verifiedVendorTypes[application.id] ?? application.vendor_type ?? 'restaurant')
        : undefined
    decisionMutation.mutate(
      { applicationId: application.id, decision, verifiedVendorType },
      {
        onSuccess: () => {
          setMessage(
            `${application.name} was ${decision === 'approve' ? 'approved' : 'rejected'}.`,
          )
        },
      },
    )
  }

  const applications = applicationsQuery.data ?? []

  return (
    <AppShell>
      <Container className="max-w-4xl py-12 sm:py-16">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <h1 className="font-display text-3xl font-semibold">
              Restaurant applications
            </h1>
            <p className="mt-2 text-ink-muted">
              Review campus kitchen onboarding applications.
            </p>
          </div>
          <Button
            variant="ghost"
            disabled={applicationsQuery.isFetching || decisionMutation.isPending}
            onClick={() => void applicationsQuery.refetch()}
          >
            {applicationsQuery.isFetching ? 'Refreshing…' : 'Refresh'}
          </Button>
        </div>

        <div className="mt-6 flex flex-wrap gap-2" role="group" aria-label="Filter applications by status">
          {STATUS_FILTERS.map((filter) => (
            <Button
              key={filter.value}
              variant={statusFilter === filter.value ? 'primary' : 'ghost'}
              className="px-4 py-2 text-xs sm:text-sm"
              onClick={() => {
                setStatusFilter(filter.value)
                setPageOffset(0)
                setMessage(null)
              }}
            >
              {filter.label}
            </Button>
          ))}
        </div>

        {message ? (
          <p className="mt-5 text-sm text-sage" role="status">
            {message}
          </p>
        ) : null}
        {decisionMutation.isError ? (
          <p className="mt-5 text-sm text-red-700" role="alert">
            {decisionMutation.error.message ||
              'The application decision could not be saved.'}
          </p>
        ) : null}

        {applicationsQuery.isPending ? (
          <ApplicationsListSkeleton label="Loading applications…" />
        ) : applicationsQuery.isError ? (
          <div className="mt-8 rounded-2xl border border-line bg-card p-6">
            <p className="text-sm text-red-700" role="alert">
              {applicationsQuery.error.message ||
                'Could not load restaurant applications.'}
            </p>
            <Button
              className="mt-4"
              disabled={applicationsQuery.isFetching}
              onClick={() => void applicationsQuery.refetch()}
            >
              {applicationsQuery.isFetching ? 'Retrying…' : 'Retry'}
            </Button>
          </div>
        ) : applications.length === 0 ? (
          <p className="mt-8 rounded-2xl border border-line bg-card p-6 text-ink-muted">
            There are no {statusFilter} applications.
          </p>
        ) : (
          <>
            <ul className="mt-8 space-y-5">
              {applications.map((application) => (
                <li
                  className="space-y-4 rounded-2xl border border-line bg-card p-6"
                  key={application.id}
                >
                  <div>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h2 className="font-display text-xl font-semibold">
                        {application.name}
                      </h2>
                      <span className="rounded-full border border-line bg-paper px-3 py-1 text-xs font-medium capitalize text-ink">
                        {application.status}
                      </span>
                    </div>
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
                  {application.status === 'pending' ? (
                    <div className="space-y-3">
                      <label className="block text-sm">
                        <span className="font-medium text-ink">
                          Verify vendor type before approval
                        </span>
                        <select
                          aria-label={`Verify vendor type for ${application.name}`}
                          className="mt-1 block w-full max-w-xs rounded-xl border border-line bg-paper px-3 py-2 text-sm text-ink"
                          value={
                            verifiedVendorTypes[application.id] ??
                            application.vendor_type ??
                            'restaurant'
                          }
                          onChange={(event) => {
                            const nextType = event.target.value as
                              | 'shop'
                              | 'restaurant'
                              | 'street_food'
                            setVerifiedVendorTypes((current) => ({
                              ...current,
                              [application.id]: nextType,
                            }))
                          }}
                        >
                          <option value="shop">Campus Shop (5% commission)</option>
                          <option value="restaurant">Restaurant / Cafe (8% commission)</option>
                          <option value="street_food">Street Food Stall (8% commission)</option>
                        </select>
                      </label>
                      <div className="flex flex-wrap gap-3">
                        <Button
                          disabled={decisionMutation.isPending}
                          onClick={() => decide(application, 'approve')}
                        >
                          {activeDecisionId === application.id ? 'Saving…' : 'Approve'}
                        </Button>
                        <Button
                          variant="ghost"
                          disabled={decisionMutation.isPending}
                          onClick={() => decide(application, 'reject')}
                        >
                          Reject
                        </Button>
                      </div>
                    </div>
                  ) : null}
                </li>
              ))}
            </ul>

            {pageOffset > 0 || applications.length >= APPLICATIONS_PAGE_SIZE ? (
              <div className="mt-6 flex flex-wrap items-center justify-between gap-3">
                <Button
                  variant="ghost"
                  disabled={pageOffset === 0 || applicationsQuery.isFetching}
                  onClick={() =>
                    setPageOffset((current) => Math.max(0, current - APPLICATIONS_PAGE_SIZE))
                  }
                >
                  Previous page
                </Button>
                <Button
                  variant="ghost"
                  disabled={
                    applications.length < APPLICATIONS_PAGE_SIZE ||
                    applicationsQuery.isFetching
                  }
                  onClick={() =>
                    setPageOffset((current) => current + APPLICATIONS_PAGE_SIZE)
                  }
                >
                  Next page
                </Button>
              </div>
            ) : null}
          </>
        )}
      </Container>
    </AppShell>
  )
}
