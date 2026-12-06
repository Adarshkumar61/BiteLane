import { useEffect, useState, type ReactNode } from 'react'
import { Link, Navigate, useLocation } from 'react-router-dom'
import { useAuth } from '@/auth/AuthContext'
import { Button } from '@/components/ui/Button'
import { ApiError, fetchCurrentProfile } from '@/lib/api'
import type { Profile, UserRole } from '@/types'

type ProfileCheck =
  | { userId: string; profile: Profile }
  | { userId: string; error: unknown }

type ProtectedRouteProps = {
  children: ReactNode
  allowedRole?: UserRole
  requireCompleteProfile?: boolean
}

export function ProtectedRoute({
  children,
  allowedRole,
  requireCompleteProfile = false,
}: ProtectedRouteProps) {
  const { session, loading, signOut } = useAuth()
  const location = useLocation()
  const [profileCheck, setProfileCheck] = useState<ProfileCheck | null>(null)
  const [reloadNonce, setReloadNonce] = useState(0)
  const userId = session?.user.id
  const needsProfileCheck = Boolean(allowedRole || requireCompleteProfile)

  useEffect(() => {
    if (!needsProfileCheck || !userId) {
      return
    }

    let active = true
    void fetchCurrentProfile()
      .then((profile) => {
        if (active) {
          setProfileCheck({ userId, profile })
        }
      })
      .catch((error: unknown) => {
        if (active) {
          setProfileCheck({ userId, error })
        }
      })

    return () => {
      active = false
    }
  }, [needsProfileCheck, reloadNonce, userId])

  if (loading) {
    return (
      <p className="p-8 text-center text-ink-muted" role="status">
        Restoring session…
      </p>
    )
  }

  if (!session) {
    return <Navigate to="/login" replace state={{ from: location }} />
  }

  if (!needsProfileCheck) {
    return children
  }

  if (!userId || profileCheck?.userId !== userId) {
    return (
      <p className="p-8 text-center text-ink-muted" role="status">
        Checking your account…
      </p>
    )
  }

  if ('error' in profileCheck) {
    if (profileCheck.error instanceof ApiError && profileCheck.error.status === 401) {
      return <Navigate to="/login" replace state={{ from: location }} />
    }
    if (profileCheck.error instanceof ApiError && profileCheck.error.status === 403) {
      return (
        <div className="mx-auto max-w-md p-8 text-center">
          <p className="text-sm text-red-700" role="alert">
            {profileCheck.error.message || 'Your account access is unavailable or suspended.'}
          </p>
          <div className="mt-4 flex flex-wrap justify-center gap-3">
            <Button type="button" variant="secondary" onClick={() => void signOut()}>
              Sign out
            </Button>
          </div>
        </div>
      )
    }
    return (
      <div className="mx-auto max-w-md p-8 text-center">
        <p className="text-sm text-red-700" role="alert">
          We could not verify your account details. Please try again.
        </p>
        <div className="mt-4 flex flex-wrap justify-center gap-3">
          <Button
            type="button"
            onClick={() => {
              setProfileCheck(null)
              setReloadNonce((n) => n + 1)
            }}
          >
            Retry
          </Button>
          <Link className="self-center text-sm underline" to="/app">
            Return to account
          </Link>
        </div>
      </div>
    )
  }

  if (allowedRole && profileCheck.profile.role !== allowedRole) {
    return <Navigate to="/app" replace />
  }

  if (
    requireCompleteProfile &&
    profileCheck.profile.role === 'customer' &&
    !profileCheck.profile.has_restaurant_access &&
    !profileCheck.profile.profile_completed
  ) {
    return (
      <Navigate
        to="/complete-profile"
        replace
        state={{ from: location }}
      />
    )
  }

  return children
}
