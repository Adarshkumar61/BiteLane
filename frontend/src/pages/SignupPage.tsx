import { useState, type FormEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'

export function SignupPage() {
  const { signUp, isConfigured } = useAuth()
  const [fullName, setFullName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [confirmationEmail, setConfirmationEmail] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const navigate = useNavigate()

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError(null)
    setConfirmationEmail(null)
    setSubmitting(true)
    try {
      const hasSession = await signUp(email, password, fullName)
      if (hasSession) {
        navigate('/app', { replace: true })
      } else {
        setConfirmationEmail(email)
      }
    } catch (caught: unknown) {
      setError(caught instanceof Error ? caught.message : 'Sign up failed.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <AppShell>
      <Container className="max-w-xl py-16">
        <h1 className="font-display text-3xl font-semibold">Create an account</h1>
        <p className="mt-2 text-ink-muted">
          New accounts are provisioned with the customer role.
        </p>
        <form className="mt-8 space-y-5" onSubmit={handleSubmit}>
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
            Email
            <input
              className="mt-2 w-full rounded-xl border border-line bg-card px-4 py-3"
              type="email"
              autoComplete="email"
              required
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
          </label>
          <label className="block text-sm font-medium">
            Password
            <input
              className="mt-2 w-full rounded-xl border border-line bg-card px-4 py-3"
              type="password"
              autoComplete="new-password"
              minLength={6}
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
          </label>
          {error ? <p className="text-sm text-red-700" role="alert">{error}</p> : null}
          {confirmationEmail ? (
            <div className="space-y-3 rounded-xl bg-sage/10 p-4" role="status">
              <p className="text-sm text-sage">
                We sent a verification email to <strong>{confirmationEmail}</strong>. Open
                the link in that email to verify your account.
              </p>
              <Link className={buttonClassName('ghost', 'px-4 py-2')} to="/login">
                Sign in
              </Link>
            </div>
          ) : null}
          {!isConfigured ? (
            <p className="text-sm text-red-700" role="alert">
              Configure the Supabase URL and publishable key to enable sign up.
            </p>
          ) : null}
          <Button type="submit" disabled={submitting || !isConfigured}>
            {submitting ? 'Creating account…' : 'Sign up'}
          </Button>
        </form>
        <p className="mt-6 text-sm text-ink-muted">
          Already registered?{' '}
          <Link className={buttonClassName('ghost', 'px-3 py-1')} to="/login">
            Sign in
          </Link>
        </p>
      </Container>
    </AppShell>
  )
}
