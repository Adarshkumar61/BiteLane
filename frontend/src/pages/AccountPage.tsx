import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { PhoneOtpForm } from '@/components/auth/PhoneOtpForm'
import { fetchCurrentProfile, fetchMyRestaurantApplications } from '@/lib/api'
import type { Profile, RestaurantApplication } from '@/types'

type AccountData = {
  userId: string
  profile: Profile | null
  applications: RestaurantApplication[]
  error: string | null
}

export function AccountPage() {
  const { session, signOut } = useAuth()
  const [accountData, setAccountData] = useState<AccountData | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [phoneLinked, setPhoneLinked] = useState(false)
  const navigate = useNavigate()
  const userId = session?.user.id

  useEffect(() => {
    if (!userId) {
      return
    }

    const currentUserId = userId
    let active = true
    async function loadAccount() {
      try {
        const currentProfile = await fetchCurrentProfile()
        const currentApplications =
          currentProfile.role === 'customer'
            ? await fetchMyRestaurantApplications()
            : []
        if (active) {
          setAccountData({
            userId: currentUserId,
            profile: currentProfile,
            applications: currentApplications,
            error: null,
          })
        }
      } catch (caught: unknown) {
        if (active) {
          setAccountData({
            userId: currentUserId,
            profile: null,
            applications: [],
            error:
              caught instanceof Error
                ? caught.message
                : 'Could not load your restaurant applications.',
          })
        }
      }
    }

    void loadAccount()
    return () => {
      active = false
    }
  }, [userId])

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

  return (
    <AppShell>
      <Container className="max-w-xl py-16">
        <h1 className="font-display text-3xl font-semibold">Account</h1>
        <p className="mt-3 text-ink-muted">
          Signed in as {session?.user.email ?? 'your account'}.
        </p>
        <section className="mt-8 rounded-2xl border border-line bg-card p-5">
          <h2 className="font-display text-xl font-semibold">Mobile number</h2>
          {session?.user.phone && session.user.phone_confirmed_at ? (
            <p className="mt-3 text-sm text-sage" role="status">
              Verified: {session.user.phone}
            </p>
          ) : (
            <>
              <p className="mt-3 text-sm text-ink-muted">
                Keep this account and its order history. Verify a mobile number here
                to add phone sign-in; we will not create or merge another account.
              </p>
              {phoneLinked ? (
                <p className="mt-4 text-sm text-sage" role="status">
                  Your mobile number has been verified and linked to this account.
                </p>
              ) : (
                <div className="mt-5">
                  <PhoneOtpForm
                    mode="link"
                    onVerified={() => setPhoneLinked(true)}
                  />
                </div>
              )}
            </>
          )}
        </section>
        {!currentAccount ? (
          <p className="mt-6 text-ink-muted" role="status">
            Loading your account…
          </p>
        ) : currentAccount.error ? (
          <p className="mt-6 text-sm text-red-700" role="alert">{currentAccount.error}</p>
        ) : currentAccount.profile?.role === 'customer' ? (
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
            {currentAccount.applications.length === 0 ? (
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
        ) : currentAccount.profile?.role === 'admin' ? (
          <Link
            className="mt-8 inline-block rounded-full bg-chili px-4 py-2 text-sm font-semibold text-white"
            to="/admin/restaurant-applications"
          >
            Review restaurant applications
          </Link>
        ) : null}
        {currentAccount?.profile ? (
          <Link
            className="mt-5 inline-block rounded-full border border-line px-4 py-2 text-sm font-semibold"
            to="/restaurants"
          >
            Restaurant management
          </Link>
        ) : null}
        {error ? <p className="mt-4 text-sm text-red-700" role="alert">{error}</p> : null}
        <Button className="mt-6" disabled={submitting} onClick={() => void handleSignOut()}>
          {submitting ? 'Signing out…' : 'Sign out'}
        </Button>
      </Container>
    </AppShell>
  )
}
