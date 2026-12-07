import { useEffect, useState, type ReactNode } from 'react'
import { Link, Navigate, useLocation } from 'react-router-dom'
import { useAuth } from '@/auth/AuthContext'
import { Button } from '@/components/ui/Button'
import { RouteSuspenseFallback } from '@/components/ui/Skeleton'
import { ApiError, fetchCurrentProfile } from '@/lib/api'
import type { Profile, UserRole } from '@/types'

type ProfileCheck =
  | { userId: string; profile: Profile }
  | { userId: string; error: unknown }

type ProtectedRouteProps = {
  children: ReactNode
  allowedRole?: UserRole
  requireCompleteProfile?: boolean
  requireRestaurantAccess?: boolean
}

export function ProtectedRoute({
  children,
  allowedRole,
  requireCompleteProfile = false,
  requireRestaurantAccess = false,
}: ProtectedRouteProps) {
  const { session, loading, signOut } = useAuth()
  const location = useLocation()
  const [profileCheck, setProfileCheck] = useState<ProfileCheck | null>(null)
  const [reloadNonce, setReloadNonce] = useState(0)
  const userId = session?.user.id
  const needsProfileCheck = Boolean(
    allowedRole || requireCompleteProfile || requireRestaurantAccess,
  )

  useEffect(() => {
    if (!needsProfileCheck || !userId) {
      return
    }

    const controller = new AbortController()
    let active = true
    void fetchCurrentProfile({ signal: controller.signal })
      .then((profile) => {
        if (active) {
          setProfileCheck({ userId, profile })
        }
      })
      .catch((error: unknown) => {
        if (active && !(error instanceof DOMException && error.name === 'AbortError')) {
          setProfileCheck({ userId, error })
        }
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [needsProfileCheck, reloadNonce, userId])

  if (loading) {
    return (
      <div role="status" aria-busy="true">
        <span className="sr-only">Restoring session…</span>
        <RouteSuspenseFallback />
      </div>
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
      <div role="status" aria-busy="true">
        <span className="sr-only">Checking your account…</span>
        <RouteSuspenseFallback />
      </div>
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
    requireRestaurantAccess &&
    (profileCheck.profile.role !== 'customer' ||
      !profileCheck.profile.has_restaurant_access)
  ) {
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
