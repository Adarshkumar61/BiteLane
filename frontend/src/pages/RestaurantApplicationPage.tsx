import { useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { AppShell } from '@/components/layout/AppShell'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { createRestaurantApplication } from '@/lib/api'

export function RestaurantApplicationPage() {
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [address, setAddress] = useState('')
  const [phone, setPhone] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [submitted, setSubmitted] = useState(false)

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError(null)
    setSubmitted(false)

    if (!name.trim()) {
      setError('Enter a restaurant name.')
      return
    }

    setSubmitting(true)
    try {
      await createRestaurantApplication({
        name: name.trim(),
        description: description.trim() || null,
        address: address.trim() || null,
        phone: phone.trim() || null,
      })
      setSubmitted(true)
    } catch (caught: unknown) {
      setError(
        caught instanceof Error
          ? caught.message
          : 'Your application could not be submitted. Please try again.',
      )
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <AppShell>
      <Container className="max-w-2xl py-16">
        <h1 className="font-display text-3xl font-semibold">Register a restaurant</h1>
        <p className="mt-2 text-ink-muted">
          Submit your restaurant details for review.
        </p>
        {submitted ? (
          <div className="mt-6 space-y-3 rounded-xl bg-sage/10 p-4" role="status">
            <p className="text-sm text-sage">
              Your application was submitted and is pending review.
            </p>
            <Link className={buttonClassName('ghost', 'px-4 py-2')} to="/app">
              View application status
            </Link>
          </div>
        ) : null}
        <form className="mt-8 space-y-5" onSubmit={handleSubmit}>
          <label className="block text-sm font-medium">
            Restaurant name
            <input
              className="mt-2 w-full rounded-xl border border-line bg-card px-4 py-3"
              type="text"
              autoComplete="organization"
              maxLength={200}
              required
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          </label>
          <label className="block text-sm font-medium">
            Description
            <textarea
              className="mt-2 w-full rounded-xl border border-line bg-card px-4 py-3"
              rows={4}
              value={description}
              onChange={(event) => setDescription(event.target.value)}
            />
          </label>
          <label className="block text-sm font-medium">
            Address
            <textarea
              className="mt-2 w-full rounded-xl border border-line bg-card px-4 py-3"
              rows={2}
              value={address}
              onChange={(event) => setAddress(event.target.value)}
            />
          </label>
          <label className="block text-sm font-medium">
            Phone
            <input
              className="mt-2 w-full rounded-xl border border-line bg-card px-4 py-3"
              type="tel"
              autoComplete="tel"
              maxLength={32}
              value={phone}
              onChange={(event) => setPhone(event.target.value)}
            />
          </label>
          {error ? <p className="text-sm text-red-700" role="alert">{error}</p> : null}
          <Button type="submit" disabled={submitting}>
            {submitting ? 'Submitting…' : 'Submit application'}
          </Button>
        </form>
      </Container>
    </AppShell>
  )
}
