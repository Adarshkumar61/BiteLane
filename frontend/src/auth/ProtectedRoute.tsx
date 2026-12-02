import { useEffect, useState, type ReactNode } from 'react'
import { Link, Navigate, useLocation } from 'react-router-dom'
import { useAuth } from '@/auth/AuthContext'
import { ApiError, fetchCurrentProfile } from '@/lib/api'
import type { Profile, UserRole } from '@/types'

type ProfileCheck =
  | { userId: string; profile: Profile }
  | { userId: string; error: unknown }

type ProtectedRouteProps = {
  children: ReactNode
  allowedRole?: UserRole
}

export function ProtectedRoute({
  children,
  allowedRole,
}: ProtectedRouteProps) {
  const { session, loading } = useAuth()
  const location = useLocation()
  const [profileCheck, setProfileCheck] = useState<ProfileCheck | null>(null)
  const userId = session?.user.id

  useEffect(() => {
    if (!allowedRole || !userId) {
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
  }, [allowedRole, userId])

  if (loading) {
    return <p className="p-8 text-center" role="status">Restoring session…</p>
  }

  if (!session) {
    return <Navigate to="/login" replace state={{ from: location }} />
  }

  if (!allowedRole) {
    return children
  }

  if (!userId || profileCheck?.userId !== userId) {
    return <p className="p-8 text-center" role="status">Checking your account…</p>
  }

  if ('error' in profileCheck) {
    if (profileCheck.error instanceof ApiError && profileCheck.error.status === 401) {
      return <Navigate to="/login" replace state={{ from: location }} />
    }
    return (
      <div className="p-8 text-center">
        <p className="text-sm text-red-700" role="alert">
          We could not verify your account permissions. Please try again.
        </p>
        <Link className="mt-4 inline-block underline" to="/app">
          Return to account
        </Link>
      </div>
    )
  }

  if (profileCheck.profile.role !== allowedRole) {
    return <Navigate to="/app" replace />
  }

  return children
}
