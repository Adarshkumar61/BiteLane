import { useRef, useState } from 'react'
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
  const fullNameInputRef = useRef<HTMLInputElement | null>(null)
  const navigate = useNavigate()

  return (
    <AppShell>
      <Container className="max-w-xl py-12 sm:py-16">
        <h1 className="font-display text-3xl font-semibold">Create an account</h1>
        <p className="mt-2 text-ink-muted">
          Verify your Indian mobile number with an SMS code to create a customer account.
          Email is optional.
        </p>
        <p className="mt-2 text-sm text-ink-muted">
          Already have a BiteLane account? Sign in using your original phone number
          or your existing email and password instead of creating another account—creating
          a second account will not give you access to your existing order history.
        </p>
        <section
          className="mt-8 space-y-5 rounded-2xl border border-line bg-card p-6"
          aria-label="Mobile OTP registration"
        >
          <label className="block text-sm font-medium" htmlFor="signup-full-name">
            Full name
            <input
              id="signup-full-name"
              ref={fullNameInputRef}
              className="mt-2 w-full rounded-xl border border-line bg-paper px-4 py-3"
              type="text"
              autoComplete="name"
              required
              value={fullName}
              onChange={(event) => setFullName(event.target.value)}
            />
          </label>
          <label className="block text-sm font-medium" htmlFor="signup-email">
            Email <span className="font-normal text-ink-muted">(optional)</span>
            <input
              id="signup-email"
              className="mt-2 w-full rounded-xl border border-line bg-paper px-4 py-3"
              type="email"
              autoComplete="email"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
          </label>
          <PhoneOtpForm
            mode="sign-up"
            fullName={fullName.trim()}
            email={email.trim() || undefined}
            beforeRequestOtp={() => {
              if (!fullName.trim()) {
                fullNameInputRef.current?.focus()
                return 'Enter your full name to create your account.'
              }
              return null
            }}
            onVerified={() => navigate('/app', { replace: true })}
          />
          {!isConfigured ? (
            <p className="text-sm text-red-700" role="alert">
              Configure the Supabase URL and publishable key to enable sign up.
            </p>
          ) : null}
        </section>
        <p className="mt-6 text-sm text-ink-muted">
          Already registered?{' '}
          <Link className={buttonClassName('ghost', 'px-3 py-1')} to="/login">
            Continue with email or sign in
          </Link>
        </p>
      </Container>
    </AppShell>
  )
}
