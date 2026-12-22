import { useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Store, UtensilsCrossed, Flame } from 'lucide-react'
import { Link } from 'react-router-dom'
import { PROFILE_QUERY_STALE_TIME_MS } from '@/app/query-client'
import { useAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { createRestaurantApplication, fetchMyRestaurants } from '@/lib/api'
import { VENDOR_TYPE_OPTIONS } from '@/lib/vendor-types'
import type { VendorType } from '@/types'

const VENDOR_TYPE_ICONS: Record<VendorType, typeof Store> = {
  shop: Store,
  restaurant: UtensilsCrossed,
  street_food: Flame,
}

export function RestaurantApplicationPage() {
  const { session } = useAuth()
  const queryClient = useQueryClient()
  const userId = session?.user.id ?? 'anonymous'

  const existingVendorsQuery = useQuery({
    queryKey: ['restaurants', userId, 'mine'],
    queryFn: async ({ signal }) => (await fetchMyRestaurants({ signal })) ?? [],
    enabled: Boolean(session?.user.id && typeof fetchMyRestaurants === 'function'),
    staleTime: PROFILE_QUERY_STALE_TIME_MS,
    retry: false,
  })

  const [vendorType, setVendorType] = useState<VendorType | null>(null)
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [address, setAddress] = useState('')
  const [phone, setPhone] = useState('')
  const [ownerFullName, setOwnerFullName] = useState('')
  const [panNumber, setPanNumber] = useState('')
  const [fssaiNumber, setFssaiNumber] = useState('')
  const [gstNumber, setGstNumber] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [submitted, setSubmitted] = useState(false)

  const activeVendor = (existingVendorsQuery.data ?? []).find(
    (entry) => entry.status !== 'rejected',
  )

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

    const trimmedOwnerName = ownerFullName.trim()
    const trimmedPan = panNumber.replaceAll(' ', '').trim().toUpperCase()
    const trimmedFssai = fssaiNumber.replaceAll(' ', '').trim()
    const trimmedGst = gstNumber.replaceAll(' ', '').trim().toUpperCase()

    if (trimmedPan && !/^[A-Z]{5}[0-9]{4}[A-Z]$/.test(trimmedPan)) {
      setError('Enter a valid 10-character PAN (e.g. ABCDE1234F).')
      return
    }
    if (trimmedFssai && !/^[0-9]{14}$/.test(trimmedFssai)) {
      setError('Enter a valid 14-digit FSSAI license number.')
      return
    }
    if (
      trimmedGst &&
      !/^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/.test(trimmedGst)
    ) {
      setError('Enter a valid 15-character GSTIN.')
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
        ...(trimmedOwnerName ? { owner_full_name: trimmedOwnerName } : {}),
        ...(trimmedPan ? { pan_number: trimmedPan } : {}),
        ...(trimmedFssai ? { fssai_number: trimmedFssai } : {}),
        ...(trimmedGst ? { gst_number: trimmedGst } : {}),
      })
      setSubmitted(true)
      if (session?.user.id) {
        void queryClient.invalidateQueries({
          queryKey: ['restaurants', userId, 'mine'],
        })
        void queryClient.invalidateQueries({
          queryKey: ['current-profile', userId],
        })
      }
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

        {submitted ? (
          <section
            className="mt-8 space-y-4 rounded-2xl border border-sage/35 bg-sage/10 p-6"
            role="status"
          >
            <p className="text-base font-medium text-ink">
              Application verification is in process.
            </p>
            <p className="text-sm text-sage">
              Your application was submitted and is pending review.
            </p>
            <p className="text-xs text-ink-muted">
              Only one shop or restaurant registration is allowed per account.
            </p>
            <div>
              <Link className={buttonClassName('primary', 'px-5 py-2.5')} to="/restaurants">
                Open Vendor Dashboard
              </Link>
            </div>
          </section>
        ) : activeVendor ? (
          <section
            className="mt-8 space-y-4 rounded-2xl border border-line bg-card p-6"
            role="status"
          >
            <p className="text-base font-medium text-ink">
              {activeVendor.status === 'pending'
                ? 'Application verification is in process.'
                : `${activeVendor.name} is already registered on this account.`}
            </p>
            <p className="text-sm text-ink-muted">
              Only one shop or restaurant registration is allowed per account.
            </p>
            <div>
              <Link className={buttonClassName('primary', 'px-5 py-2.5')} to="/restaurants">
                Open Vendor Dashboard
              </Link>
            </div>
          </section>
        ) : (
          <>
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

                <fieldset className="space-y-4 rounded-2xl border border-line bg-card/70 p-4">
                  <legend className="px-1 text-xs font-semibold tracking-wide text-ink-muted uppercase">
                    KYC &amp; verification details (optional for review)
                  </legend>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <label className="block text-sm font-medium">
                      Owner full name
                      <input
                        className="mt-1.5 w-full rounded-xl border border-line bg-paper px-3.5 py-2.5 text-sm"
                        type="text"
                        maxLength={120}
                        placeholder="Registered owner name"
                        value={ownerFullName}
                        onChange={(event) => setOwnerFullName(event.target.value)}
                      />
                    </label>
                    <label className="block text-sm font-medium">
                      PAN number
                      <input
                        className="mt-1.5 w-full rounded-xl border border-line bg-paper px-3.5 py-2.5 text-sm uppercase"
                        type="text"
                        maxLength={10}
                        placeholder="ABCDE1234F"
                        value={panNumber}
                        onChange={(event) => setPanNumber(event.target.value.toUpperCase())}
                      />
                    </label>
                    <label className="block text-sm font-medium">
                      FSSAI license number
                      <input
                        className="mt-1.5 w-full rounded-xl border border-line bg-paper px-3.5 py-2.5 text-sm"
                        type="text"
                        inputMode="numeric"
                        maxLength={14}
                        placeholder="14-digit FSSAI ID"
                        value={fssaiNumber}
                        onChange={(event) => setFssaiNumber(event.target.value.replace(/\D/g, '').slice(0, 14))}
                      />
                    </label>
                    <label className="block text-sm font-medium">
                      GSTIN (optional)
                      <input
                        className="mt-1.5 w-full rounded-xl border border-line bg-paper px-3.5 py-2.5 text-sm uppercase"
                        type="text"
                        maxLength={15}
                        placeholder="15-character GSTIN"
                        value={gstNumber}
                        onChange={(event) => setGstNumber(event.target.value.toUpperCase())}
                      />
                    </label>
                  </div>
                </fieldset>

                {error ? <p className="text-sm text-red-700" role="alert">{error}</p> : null}
                <Button type="submit" disabled={submitting}>
                  {submitting ? 'Submitting…' : 'Submit application'}
                </Button>
              </form>
            ) : null}
          </>
        )}
      </Container>
    </AppShell>
  )
}