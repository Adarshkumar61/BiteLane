import { useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate } from 'react-router-dom'
import { useAuth } from '@/auth/AuthContext'
import { ProfileForm } from '@/components/auth/ProfileForm'
import { AppShell } from '@/components/layout/AppShell'
import { Button } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { Skeleton } from '@/components/ui/Skeleton'
import { PushNotificationSettings } from '@/components/notifications/PushNotificationSettings'
import { fetchCurrentProfile, fetchMyRestaurantApplications } from '@/lib/api'
import type { Profile, RestaurantApplication } from '@/types'

type AccountData = {
  userId: string
  profile: Profile | null
  applications: RestaurantApplication[]
  profileError: string | null
  applicationsError: string | null
}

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
  const [accountData, setAccountData] = useState<AccountData | null>(null)
  const [editingProfile, setEditingProfile] = useState(false)
  const [profileSavedMessage, setProfileSavedMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const userId = session?.user.id

  useEffect(() => {
    if (!userId) {
      return
    }

    const currentUserId = userId
    let active = true
    async function loadAccount() {
      let currentProfile: Profile
      try {
        currentProfile = await fetchCurrentProfile()
      } catch (caught: unknown) {
        if (active) {
          setAccountData({
            userId: currentUserId,
            profile: null,
            applications: [],
            profileError:
              caught instanceof Error
                ? caught.message
                : 'Could not load your account.',
            applicationsError: null,
          })
        }
        return
      }

      if (active) {
        queryClient.setQueryData(['current-profile', currentUserId], currentProfile)
        setAccountData({
          userId: currentUserId,
          profile: currentProfile,
          applications: [],
          profileError: null,
          applicationsError: null,
        })
      }

      if (currentProfile.role !== 'customer') {
        return
      }

      try {
        const currentApplications = await fetchMyRestaurantApplications()
        if (active) {
          setAccountData((current) =>
            current && current.userId === currentUserId
              ? { ...current, applications: currentApplications, applicationsError: null }
              : current,
          )
        }
      } catch (caught: unknown) {
        if (active) {
          setAccountData((current) =>
            current && current.userId === currentUserId
              ? {
                  ...current,
                  applicationsError:
                    caught instanceof Error
                      ? caught.message
                      : 'Could not load your restaurant applications.',
                }
              : current,
          )
        }
      }
    }

    void loadAccount()
    return () => {
      active = false
    }
  }, [queryClient, userId])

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

  const currentAccount = accountData?.userId === userId ? accountData : null
  const profile = currentAccount?.profile ?? null
  const accountIdentifier =
    profile?.email ||
    session?.user.email ||
    profile?.phone ||
    profile?.verified_phone ||
    session?.user.phone ||
    'your account'
  const googleName = extractGoogleMetadataName(session?.user.user_metadata)

  return (
    <AppShell>
      <Container className="max-w-xl py-16">
        <h1 className="font-display text-3xl font-semibold">Account</h1>
        <p className="mt-3 text-ink-muted">
          Signed in as {accountIdentifier}.
        </p>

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

          {!currentAccount ? (
            <div className="mt-4 space-y-3" role="status">
              <Skeleton className="h-4 w-48" />
              <Skeleton className="h-4 w-64" />
              <span className="sr-only">Loading profile details…</span>
            </div>
          ) : currentAccount.profileError ? (
            <p className="mt-3 text-sm text-red-700" role="alert">
              {currentAccount.profileError}
            </p>
          ) : profile && editingProfile ? (
            <div className="mt-5">
              <ProfileForm
                key={profile.id}
                profile={profile}
                initialGoogleName={googleName}
                mode="edit"
                onSaved={(updated) => {
                  if (userId) {
                    queryClient.setQueryData(['current-profile', userId], updated)
                  }
                  setAccountData((current) =>
                    current && current.userId === userId
                      ? { ...current, profile: updated, profileError: null }
                      : current,
                  )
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

        {!currentAccount ? (
          <p className="mt-6 text-ink-muted" role="status">
            Loading your account…
          </p>
        ) : currentAccount.profileError ? (
          <p className="mt-6 text-sm text-red-700" role="alert">
            {currentAccount.profileError}
          </p>
        ) : currentAccount.profile?.role === 'customer' ? (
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
                  className="rounded-full bg-chili px-4 py-2 text-sm font-semibold text-white"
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
                  className="rounded-full bg-chili px-4 py-2 text-sm font-semibold text-white"
                  to="/restaurants/apply"
                >
                  Apply to register a restaurant
                </Link>
              </div>
              {currentAccount.applicationsError ? (
                <p className="mt-4 text-sm text-red-700" role="alert">
                  {currentAccount.applicationsError}
                </p>
              ) : currentAccount.applications.length === 0 ? (
                <p className="mt-4 text-ink-muted">You have no restaurant applications.</p>
              ) : (
                <ul className="mt-5 space-y-3">
                  {currentAccount.applications.map((application) => (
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
        ) : currentAccount.profile?.role === 'admin' ? (
          <Link
            className="mt-8 inline-block rounded-full bg-chili px-4 py-2 text-sm font-semibold text-white"
            to="/admin/restaurant-applications"
          >
            Review restaurant applications
          </Link>
        ) : null}

        {currentAccount?.profile ? (
          <>
            <div className="mt-8">
              <PushNotificationSettings context="account" />
            </div>
            <Link
              className="mt-5 inline-block rounded-full border border-line px-4 py-2 text-sm font-semibold"
              to="/restaurants"
            >
              Restaurant management
            </Link>
          </>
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
