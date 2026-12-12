import { useState, type FormEvent } from 'react'
import { Store, UtensilsCrossed, Flame } from 'lucide-react'
import { Link } from 'react-router-dom'
import { AppShell } from '@/components/layout/AppShell'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { createRestaurantApplication } from '@/lib/api'
import { VENDOR_TYPE_OPTIONS } from '@/lib/vendor-types'
import type { VendorType } from '@/types'

const VENDOR_TYPE_ICONS: Record<VendorType, typeof Store> = {
  shop: Store,
  restaurant: UtensilsCrossed,
  street_food: Flame,
}

export function RestaurantApplicationPage() {
  const [vendorType, setVendorType] = useState<VendorType | null>(null)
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

    if (!vendorType) {
      setError('Select your vendor category above first.')
      return
    }
    if (!name.trim()) {
      setError('Enter a business name.')
      return
    }

    setSubmitting(true)
    try {
      await createRestaurantApplication({
        name: name.trim(),
        vendor_type: vendorType,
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
        <h1 className="font-display text-3xl font-semibold">Partner with BiteLane</h1>
        <p className="mt-2 text-ink-muted">
          Choose what you run on campus, then submit your store details for review.
        </p>

        <section className="mt-8" aria-labelledby="vendor-type-heading">
          <h2 id="vendor-type-heading" className="text-sm font-semibold text-ink">
            1. Select your business type
          </h2>
          <div
            role="radiogroup"
            aria-label="Vendor type"
            className="mt-3 grid gap-3 sm:grid-cols-3"
          >
            {VENDOR_TYPE_OPTIONS.map((option) => {
              const selected = vendorType === option.value
              const Icon = VENDOR_TYPE_ICONS[option.value]
              return (
                <button
                  key={option.value}
                  type="button"
                  role="radio"
                  aria-checked={selected}
                  onClick={() => {
                    setVendorType(option.value)
                    setError(null)
                  }}
                  className={`flex flex-col items-start rounded-2xl border p-4 text-left transition ${
                    selected
                      ? 'border-chili bg-chili/5 ring-2 ring-chili/25'
                      : 'border-line bg-card hover:border-ink/40'
                  }`}
                >
                  <span
                    className={`flex h-9 w-9 items-center justify-center rounded-xl ${
                      selected ? 'bg-chili text-white' : 'bg-paper text-chili'
                    }`}
                  >
                    <Icon size={18} aria-hidden />
                  </span>
                  <span className="mt-3 font-semibold text-ink">{option.label}</span>
                  <span className="mt-1 text-xs leading-relaxed text-ink-muted">
                    {option.tagline}
                  </span>
                </button>
              )
            })}
          </div>
        </section>

        {submitted ? (
          <div className="mt-6 space-y-3 rounded-xl bg-sage/10 p-4" role="status">
            <p className="text-sm text-sage">
              Your application was submitted and is pending review.
            </p>
            <Link className={buttonClassName('ghost', 'px-4 py-2')} to="/restaurants">
              Open Vendor Dashboard
            </Link>
          </div>
        ) : null}

        {vendorType ? (
          <form className="mt-8 space-y-5" onSubmit={handleSubmit}>
            <p className="text-xs text-ink-muted">
              Selected:{' '}
              <strong className="text-ink">
                {VENDOR_TYPE_OPTIONS.find((item) => item.value === vendorType)?.label}
              </strong>{' '}
              —{' '}
              {VENDOR_TYPE_OPTIONS.find((item) => item.value === vendorType)?.description}
            </p>
            <label className="block text-sm font-medium">
              Restaurant or shop name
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
        ) : null}
      </Container>
    </AppShell>
  )
}
