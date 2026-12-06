import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { PhoneOtpForm } from '@/components/auth/PhoneOtpForm'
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

type LinkState = {
  userId: string
  refreshing: boolean
  linked: boolean
  error: string | null
}

export function AccountPage() {
  const { session, signOut } = useAuth()
  const [accountData, setAccountData] = useState<AccountData | null>(null)
  const [linkState, setLinkState] = useState<LinkState | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const navigate = useNavigate()
  const userId = session?.user.id
  const isMountedRef = useRef(true)
  const latestUserIdRef = useRef<string | undefined>(userId)
  const linkRequestSeqRef = useRef(0)

  useEffect(() => {
    latestUserIdRef.current = userId
  }, [userId])

  useEffect(() => {
    isMountedRef.current = true
    return () => {
      isMountedRef.current = false
    }
  }, [])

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
  }, [userId])

  async function handlePhoneVerified() {
    if (!userId) {
      return
    }

    const targetUserId = userId
    const requestSeq = ++linkRequestSeqRef.current
    setLinkState({
      userId: targetUserId,
      refreshing: true,
      linked: false,
      error: null,
    })
    let refreshedProfile: Profile
    try {
      refreshedProfile = await fetchCurrentProfile()
    } catch (caught: unknown) {
      if (
        !isMountedRef.current ||
        latestUserIdRef.current !== targetUserId ||
        linkRequestSeqRef.current !== requestSeq
      ) {
        return
      }
      setLinkState({
        userId: targetUserId,
        refreshing: false,
        linked: false,
        error:
          caught instanceof Error
            ? caught.message
            : 'Could not confirm your updated mobile number from the server. Please refresh and check again.',
      })
      return
    }

    if (
      !isMountedRef.current ||
      latestUserIdRef.current !== targetUserId ||
      linkRequestSeqRef.current !== requestSeq
    ) {
      return
    }

    setAccountData((current) =>
      current && current.userId === targetUserId
        ? { ...current, profile: refreshedProfile, profileError: null }
        : {
            userId: targetUserId,
            profile: refreshedProfile,
            applications: [],
            profileError: null,
            applicationsError: null,
          },
    )
    if (refreshedProfile.verified_phone && refreshedProfile.phone_verified_at) {
      setLinkState({
        userId: targetUserId,
        refreshing: false,
        linked: true,
        error: null,
      })
    } else {
      setLinkState({
        userId: targetUserId,
        refreshing: false,
        linked: false,
        error:
          'Your code was verified, but your profile does not confirm a verified mobile number yet. Refresh and check again.',
      })
    }

    if (refreshedProfile.role !== 'customer') {
      return
    }

    try {
      const refreshedApplications = await fetchMyRestaurantApplications()
      if (
        !isMountedRef.current ||
        latestUserIdRef.current !== targetUserId ||
        linkRequestSeqRef.current !== requestSeq
      ) {
        return
      }
      setAccountData((current) =>
        current && current.userId === targetUserId
          ? {
              ...current,
              applications: refreshedApplications,
              applicationsError: null,
            }
          : current,
      )
    } catch (caught: unknown) {
      if (
        !isMountedRef.current ||
        latestUserIdRef.current !== targetUserId ||
        linkRequestSeqRef.current !== requestSeq
      ) {
        return
      }
      setAccountData((current) =>
        current && current.userId === targetUserId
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
  const currentLinkState = linkState?.userId === userId ? linkState : null
  const refreshingPhone = currentLinkState?.refreshing ?? false
  const verifiedPhone =
    currentAccount?.profile?.verified_phone &&
    currentAccount.profile.phone_verified_at
      ? currentAccount.profile.verified_phone
      : null
  const accountIdentifier =
    currentAccount?.profile?.email ||
    session?.user.email ||
    verifiedPhone ||
    session?.user.phone ||
    'your account'

  return (
    <AppShell>
      <Container className="max-w-xl py-16">
        <h1 className="font-display text-3xl font-semibold">Account</h1>
        <p className="mt-3 text-ink-muted">
          Signed in as {accountIdentifier}.
        </p>
        <section className="mt-8 rounded-2xl border border-line bg-card p-5">
          <h2 className="font-display text-xl font-semibold">Mobile number</h2>
          {!currentAccount ? (
            <p className="mt-3 text-sm text-ink-muted" role="status">
              Checking mobile verification status…
            </p>
          ) : currentAccount.profileError ? (
            <p className="mt-3 text-sm text-red-700" role="alert">
              Could not verify mobile number status until your profile loads.
            </p>
          ) : verifiedPhone ? (
            <>
              <p className="mt-3 text-sm text-sage" role="status">
                Verified: {verifiedPhone}
              </p>
              {currentLinkState?.linked ? (
                <p className="mt-2 text-sm text-sage" role="status">
                  Your mobile number has been verified and linked to this account.
                </p>
              ) : null}
            </>
          ) : (
            <>
              <p className="mt-3 text-sm text-ink-muted">
                Keep this account and its order history. Verify a mobile number here
                to add phone sign-in; we will not create or merge another account.
              </p>
              {refreshingPhone ? (
                <p className="mt-4 text-sm text-ink-muted" role="status">
                  Confirming linked mobile number…
                </p>
              ) : (
                <div className="mt-5">
                  <PhoneOtpForm
                    key={userId}
                    mode="link"
                    onVerified={() => void handlePhoneVerified()}
                  />
                </div>
              )}
              {currentLinkState?.error ? (
                <p className="mt-3 text-sm text-red-700" role="alert">
                  {currentLinkState.error}
                </p>
              ) : null}
            </>
          )}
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
        {error ? <p className="mt-4 text-sm text-red-700" role="alert">{error}</p> : null}
        <Button className="mt-6" disabled={submitting} onClick={() => void handleSignOut()}>
          {submitting ? 'Signing out…' : 'Sign out'}
        </Button>
      </Container>
    </AppShell>
  )
}
