import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate } from 'react-router-dom'
import { PROFILE_QUERY_STALE_TIME_MS } from '@/app/query-client'
import { useAuth } from '@/auth/AuthContext'
import { ProfileForm } from '@/components/auth/ProfileForm'
import { AppShell } from '@/components/layout/AppShell'
import { Button } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import {
  AccountProfileSkeleton,
  ApplicationsListSkeleton,
} from '@/components/ui/Skeleton'
import { PushNotificationSettings } from '@/components/notifications/PushNotificationSettings'
import { fetchCurrentProfile, fetchMyRestaurantApplications } from '@/lib/api'

function extractGoogleMetadataName(userMetadata: unknown): string | null {
  if (typeof userMetadata !== 'object' || userMetadata === null) {
    return null
  }
  const record = userMetadata as Record<string, unknown>
  for (const key of ['full_name', 'name'] as const) {
    const candidate = record[key]
    if (typeof candidate === 'string' && candidate.trim()) {
      return candidate.trim()
    }
  }
  return null
}

export function AccountPage() {
  const { session, signOut } = useAuth()
  const [editingProfile, setEditingProfile] = useState(false)
  const [profileSavedMessage, setProfileSavedMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const userId = session?.user.id ?? 'anonymous'

  const profileQuery = useQuery({
    queryKey: ['current-profile', userId],
    queryFn: ({ signal }) => fetchCurrentProfile({ signal }),
    enabled: Boolean(session?.user.id),
    staleTime: PROFILE_QUERY_STALE_TIME_MS,
    retry: false,
  })

  const profile = profileQuery.data ?? null

  const applicationsQuery = useQuery({
    queryKey: ['restaurant-applications', userId, 'mine'],
    queryFn: ({ signal }) => fetchMyRestaurantApplications({ signal }),
    enabled: Boolean(session?.user.id && profile?.role === 'customer'),
    staleTime: PROFILE_QUERY_STALE_TIME_MS,
    retry: false,
  })

  async function handleSignOut() {
    setError(null)
    setSubmitting(true)
    try {
      await signOut()
      navigate('/', { replace: true })
    } catch (caught: unknown) {
      setError(caught instanceof Error ? caught.message : 'Sign out failed.')
    } finally {
      setSubmitting(false)
    }
  }

  const accountIdentifier =
    profile?.email ||
    session?.user.email ||
    profile?.phone ||
    profile?.verified_phone ||
    session?.user.phone ||
    'your account'
  const googleName = extractGoogleMetadataName(session?.user.user_metadata)
  const applications = applicationsQuery.data ?? []

  return (
    <AppShell>
      <Container className="max-w-xl py-16">
        <h1 className="font-display text-3xl font-semibold">Account</h1>
        {!profileQuery.isPending ? (
          <p className="mt-3 text-ink-muted">
            Signed in as {accountIdentifier}.
          </p>
        ) : null}

        <section className="mt-8 rounded-2xl border border-line bg-card p-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="font-display text-xl font-semibold">
              Profile &amp; contact details
            </h2>
            {profile && !editingProfile ? (
              <Button
                type="button"
                variant="secondary"
                className="px-4 py-2 text-xs"
                onClick={() => {
                  setProfileSavedMessage(null)
                  setEditingProfile(true)
                }}
              >
                Edit profile
              </Button>
            ) : null}
          </div>

          {profileQuery.isPending ? (
            <AccountProfileSkeleton label="Loading profile details…" />
          ) : profileQuery.isError ? (
            <div className="mt-4 space-y-3">
              <p className="text-sm text-red-700" role="alert">
                {profileQuery.error.message || 'Could not load your account.'}
              </p>
              <Button
                variant="ghost"
                disabled={profileQuery.isFetching}
                onClick={() => void profileQuery.refetch()}
              >
                {profileQuery.isFetching ? 'Retrying…' : 'Retry'}
              </Button>
            </div>
          ) : profile && editingProfile ? (
            <div className="mt-5">
              <ProfileForm
                key={profile.id}
                profile={profile}
                initialGoogleName={googleName}
                mode="edit"
                onSaved={(updated) => {
                  if (session?.user.id) {
                    queryClient.setQueryData(['current-profile', userId], updated)
                  }
                  setEditingProfile(false)
                  setProfileSavedMessage('Your profile details have been updated.')
                }}
                onCancel={() => setEditingProfile(false)}
              />
            </div>
          ) : profile ? (
            <dl className="mt-4 space-y-3 text-sm">
              <div>
                <dt className="text-ink-muted">Name</dt>
                <dd className="font-medium text-ink">
                  {profile.full_name || 'Not added yet'}
                </dd>
              </div>
              <div>
                <dt className="text-ink-muted">Mobile number</dt>
                <dd className="font-medium text-ink">
                  {profile.phone || 'Not added yet'}
                </dd>
                <p className="mt-0.5 text-xs text-ink-muted">
                  {profile.phone_verified
                    ? 'Legacy OTP-verified number from an earlier sign-in.'
                    : 'Unverified contact number (manual entry, no SMS verification).'}
                </p>
              </div>
              <div>
                <dt className="text-ink-muted">Default location</dt>
                <dd className="font-medium text-ink">
                  {profile.default_location
                    ? `${profile.default_location_type === 'outside' ? 'Outside Campus' : 'Campus'} · ${profile.default_location}`
                    : 'Not added yet'}
                </dd>
              </div>
            </dl>
          ) : null}

          {profileSavedMessage ? (
            <p className="mt-4 text-sm text-sage" role="status">
              {profileSavedMessage}
            </p>
          ) : null}
        </section>

        {profileQuery.isPending ? (
          <AccountProfileSkeleton label="Loading your account…" />
        ) : profileQuery.isError ? (
          <p className="mt-6 text-sm text-red-700" role="alert">
            {profileQuery.error.message || 'Could not load your account.'}
          </p>
        ) : profile?.role === 'customer' ? (
          <>
            <section className="mt-10 rounded-2xl border border-line bg-card p-6">
              <div className="flex flex-wrap items-center justify-between gap-4">
                <div>
                  <h2 className="font-display text-2xl font-semibold">My orders</h2>
                  <p className="mt-1 text-sm text-ink-muted">
                    Track order progress and view active 4-digit pickup codes when ready.
                  </p>
                </div>
                <Link
                  className="inline-flex min-h-11 items-center rounded-full bg-chili px-4 py-2 text-sm font-semibold text-white"
                  to="/orders"
                >
                  View my orders
                </Link>
              </div>
            </section>
            <section className="mt-10">
              <div className="flex flex-wrap items-center justify-between gap-4">
                <h2 className="font-display text-2xl font-semibold">Restaurant applications</h2>
                <Link
                  className="inline-flex min-h-11 items-center rounded-full bg-chili px-4 py-2 text-sm font-semibold text-white"
                  to="/restaurants/apply"
                >
                  Apply to register a restaurant
                </Link>
              </div>
              {applicationsQuery.isPending ? (
                <ApplicationsListSkeleton label="Loading restaurant applications…" />
              ) : applicationsQuery.isError ? (
                <div className="mt-4 space-y-3">
                  <p className="text-sm text-red-700" role="alert">
                    {applicationsQuery.error.message ||
                      'Could not load your restaurant applications.'}
                  </p>
                  <Button
                    variant="ghost"
                    disabled={applicationsQuery.isFetching}
                    onClick={() => void applicationsQuery.refetch()}
                  >
                    Retry
                  </Button>
                </div>
              ) : applications.length === 0 ? (
                <p className="mt-4 text-ink-muted">You have no restaurant applications.</p>
              ) : (
                <ul className="mt-5 space-y-3">
                  {applications.map((application) => (
                    <li
                      className="rounded-xl border border-line bg-card p-4"
                      key={application.id}
                    >
                      <h3 className="font-semibold">{application.name}</h3>
                      <p className="mt-1 text-sm text-ink-muted">
                        Status: <span className="capitalize">{application.status}</span>
                      </p>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </>
        ) : profile?.role === 'admin' ? (
          <div className="mt-8 flex flex-wrap gap-3">
            <Link
              className="inline-flex min-h-11 items-center rounded-full bg-chili px-4 py-2 text-sm font-semibold text-white"
              to="/admin"
            >
              Admin dashboard
            </Link>
            <Link
              className="inline-flex min-h-11 items-center rounded-full border border-line px-4 py-2 text-sm font-semibold"
              to="/admin/restaurant-applications"
            >
              Review restaurant applications
            </Link>
          </div>
        ) : null}

        {profile && profile.role === 'customer' ? (
          <>
            <div className="mt-8">
              <PushNotificationSettings context="account" />
            </div>
            <Link
              className="mt-5 inline-flex min-h-11 items-center rounded-full border border-line px-4 py-2 text-sm font-semibold"
              to="/restaurants"
            >
              Restaurant management
            </Link>
          </>
        ) : profile ? (
          <div className="mt-8">
            <PushNotificationSettings context="account" />
          </div>
        ) : null}

        {error ? (
          <p className="mt-4 text-sm text-red-700" role="alert">
            {error}
          </p>
        ) : null}
        <Button
          className="mt-6"
          disabled={submitting}
          onClick={() => void handleSignOut()}
        >
          {submitting ? 'Signing out…' : 'Sign out'}
        </Button>
      </Container>
    </AppShell>
  )
}
