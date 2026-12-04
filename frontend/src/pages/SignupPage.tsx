import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { PhoneOtpForm } from '@/components/auth/PhoneOtpForm'

export function SignupPage() {
  const { isConfigured } = useAuth()
  const [fullName, setFullName] = useState('')
  const [email, setEmail] = useState('')
  const navigate = useNavigate()

  return (
    <AppShell>
      <Container className="max-w-xl py-16">
        <h1 className="font-display text-3xl font-semibold">Create an account</h1>
        <p className="mt-2 text-ink-muted">
          Verify your mobile number to create a customer account. Email is optional.
        </p>
        <p className="mt-2 text-sm text-ink-muted">
          If you already have a BiteLane account, sign in to that account first so
          your order history stays together.
        </p>
        <div className="mt-8 space-y-5">
          <label className="block text-sm font-medium">
            Full name
            <input
              className="mt-2 w-full rounded-xl border border-line bg-card px-4 py-3"
              type="text"
              autoComplete="name"
              required
              value={fullName}
              onChange={(event) => setFullName(event.target.value)}
            />
          </label>
          <label className="block text-sm font-medium">
            Email <span className="font-normal text-ink-muted">(optional)</span>
            <input
              className="mt-2 w-full rounded-xl border border-line bg-card px-4 py-3"
              type="email"
              autoComplete="email"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
          </label>
          {fullName.trim() ? (
            <PhoneOtpForm
              mode="sign-up"
              fullName={fullName.trim()}
              email={email.trim() || undefined}
              onVerified={() => navigate('/app', { replace: true })}
            />
          ) : (
            <p className="text-sm text-ink-muted">
              Enter your name to continue with mobile verification.
            </p>
          )}
          {!isConfigured ? (
            <p className="text-sm text-red-700" role="alert">
              Configure the Supabase URL and publishable key to enable sign up.
            </p>
          ) : null}
        </div>
        <p className="mt-6 text-sm text-ink-muted">
          Already registered?{' '}
          <Link className={buttonClassName('ghost', 'px-3 py-1')} to="/login">
            Sign in or link an existing account
          </Link>
        </p>
      </Container>
    </AppShell>
  )
}
