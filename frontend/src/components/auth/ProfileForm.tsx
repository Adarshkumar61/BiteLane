import { Building2, MapPin } from 'lucide-react'
import { useRef, useState, type FormEvent } from 'react'
import { Button } from '@/components/ui/Button'
import { updateCurrentProfile } from '@/lib/api'
import { normalizeIndianMobile, toEditableIndianMobile } from '@/lib/phone'
import type { OrderLocationType, Profile } from '@/types'

const CAMPUS_PICKUP_SUGGESTIONS = [
  'Main Gate',
  'Hostel Block',
  'Academic Block',
  'Library Courtyard',
]

const MAX_FULL_NAME_LENGTH = 200
const MAX_LOCATION_LENGTH = 500

type ProfileFormProps = {
  profile: Profile
  initialGoogleName?: string | null
  mode: 'complete' | 'edit'
  onSaved: (updatedProfile: Profile) => void
  onCancel?: () => void
}

type FieldErrors = {
  fullName?: string
  phone?: string
  locationType?: string
  location?: string
}

export function ProfileForm({
  profile,
  initialGoogleName,
  mode,
  onSaved,
  onCancel,
}: ProfileFormProps) {
  const initialName = (profile.full_name || initialGoogleName || '').trim()
  const [fullName, setFullName] = useState(initialName)
  const [phoneInput, setPhoneInput] = useState(() =>
    toEditableIndianMobile(profile.phone || profile.verified_phone),
  )
  const [locationType, setLocationType] = useState<OrderLocationType | null>(
    profile.default_location_type ?? null,
  )
  const [locationText, setLocationText] = useState(profile.default_location ?? '')
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({})
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const savingRef = useRef(false)

  function selectLocationType(nextType: OrderLocationType) {
    if (nextType !== locationType) {
      setLocationType(nextType)
      setLocationText('')
    } else {
      setLocationType(nextType)
    }
    setFieldErrors((current) => ({ ...current, locationType: undefined, location: undefined }))
    setSubmitError(null)
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (savingRef.current) {
      return
    }

    const nextErrors: FieldErrors = {}
    const cleanName = fullName.replace(/\s+/g, ' ').trim()
    if (!cleanName) {
      nextErrors.fullName = 'Enter your full name.'
    } else if (cleanName.length > MAX_FULL_NAME_LENGTH) {
      nextErrors.fullName = `Full name must be ${MAX_FULL_NAME_LENGTH} characters or fewer.`
    }

    const normalizedPhone = normalizeIndianMobile(phoneInput)
    if (!normalizedPhone) {
      nextErrors.phone =
        'Enter a valid 10-digit Indian mobile number starting with 6, 7, 8, or 9 (optional +91).'
    }

    if (locationType !== 'campus' && locationType !== 'outside') {
      nextErrors.locationType = 'Choose Campus or Outside Campus.'
    }

    const cleanLocation = locationText.trim()
    if (!cleanLocation) {
      nextErrors.location =
        locationType === 'outside'
          ? 'Enter your outside-campus street, landmark, or address.'
          : 'Enter your campus hostel, block, or pickup area.'
    } else if (cleanLocation.length > MAX_LOCATION_LENGTH) {
      nextErrors.location = `Location details must be ${MAX_LOCATION_LENGTH} characters or fewer.`
    }

    if (Object.keys(nextErrors).length > 0 || !normalizedPhone || !locationType) {
      setFieldErrors(nextErrors)
      setSubmitError('Review the highlighted fields and try again.')
      return
    }

    setFieldErrors({})
    setSubmitError(null)
    savingRef.current = true
    setSaving(true)

    try {
      const saved = await updateCurrentProfile({
        full_name: cleanName,
        phone: normalizedPhone,
        default_location_type: locationType,
        default_location: cleanLocation,
      })
      onSaved(saved)
    } catch (caught: unknown) {
      setSubmitError(
        caught instanceof Error
          ? caught.message
          : 'Could not save your profile details. Please try again.',
      )
    } finally {
      savingRef.current = false
      setSaving(false)
    }
  }

  return (
    <form className="space-y-6" noValidate onSubmit={(event) => void handleSubmit(event)}>
      <div>
        <label className="block text-sm font-medium text-ink" htmlFor="profile-full-name">
          Full name
        </label>
        <input
          id="profile-full-name"
          type="text"
          autoComplete="name"
          maxLength={MAX_FULL_NAME_LENGTH}
          required
          className="mt-2 w-full rounded-xl border border-line bg-paper px-4 py-3 text-sm"
          value={fullName}
          onChange={(event) => {
            setFullName(event.target.value)
            if (fieldErrors.fullName) {
              setFieldErrors((current) => ({ ...current, fullName: undefined }))
            }
          }}
        />
        {fieldErrors.fullName ? (
          <p className="mt-1.5 text-xs text-red-700" role="alert">
            {fieldErrors.fullName}
          </p>
        ) : null}
      </div>

      <div>
        <label className="block text-sm font-medium text-ink" htmlFor="profile-mobile-number">
          Mobile number
        </label>
        <div className="mt-2 flex overflow-hidden rounded-xl border border-line bg-paper focus-within:ring-2 focus-within:ring-chili">
          <span
            className="flex items-center border-r border-line bg-card px-3 text-sm font-semibold text-ink-muted"
            aria-hidden="true"
          >
            +91
          </span>
          <input
            id="profile-mobile-number"
            type="tel"
            inputMode="tel"
            autoComplete="tel-national"
            placeholder="98765 43210"
            className="min-w-0 flex-1 bg-transparent px-4 py-3 text-sm outline-none"
            value={phoneInput}
            onChange={(event) => {
              setPhoneInput(event.target.value)
              if (fieldErrors.phone) {
                setFieldErrors((current) => ({ ...current, phone: undefined }))
              }
            }}
          />
        </div>
        <p className="mt-1.5 text-xs text-ink-muted">
          Saved without SMS OTP as an unverified contact number so you can update it anytime.
        </p>
        {fieldErrors.phone ? (
          <p className="mt-1.5 text-xs text-red-700" role="alert">
            {fieldErrors.phone}
          </p>
        ) : null}
      </div>

      <div className="space-y-3">
        <div>
          <span className="block text-sm font-medium text-ink">
            Profile location
          </span>
          <p className="mt-1 text-xs text-ink-muted">
            Select whether you usually pick up on Campus or Outside Campus. You will
            still confirm the pickup location for each order at checkout.
          </p>
        </div>

        <div
          className="grid gap-3 sm:grid-cols-2"
          role="radiogroup"
          aria-label="Profile location type"
        >
          <button
            type="button"
            role="radio"
            aria-label="Campus"
            aria-checked={locationType === 'campus'}
            disabled={saving}
            onClick={() => selectLocationType('campus')}
            className={`flex flex-col items-start rounded-2xl border p-4 text-left transition ${
              locationType === 'campus'
                ? 'border-sage bg-sage/10 ring-2 ring-sage/30'
                : 'border-line bg-paper hover:border-ink/40'
            }`}
          >
            <span className="flex items-center gap-2 font-semibold text-ink">
              <Building2 size={18} className="text-sage" aria-hidden />
              Campus
            </span>
            <span className="mt-1 text-xs text-ink-muted">
              Inside campus hostel, block, or building
            </span>
          </button>

          <button
            type="button"
            role="radio"
            aria-label="Outside Campus"
            aria-checked={locationType === 'outside'}
            disabled={saving}
            onClick={() => selectLocationType('outside')}
            className={`flex flex-col items-start rounded-2xl border p-4 text-left transition ${
              locationType === 'outside'
                ? 'border-chili bg-chili/10 ring-2 ring-chili/30'
                : 'border-line bg-paper hover:border-ink/40'
            }`}
          >
            <span className="flex items-center gap-2 font-semibold text-ink">
              <MapPin size={18} className="text-chili" aria-hidden />
              Outside Campus
            </span>
            <span className="mt-1 text-xs text-ink-muted">
              Outside-campus landmark, road, or address
            </span>
          </button>
        </div>

        {fieldErrors.locationType ? (
          <p className="text-xs text-red-700" role="alert">
            {fieldErrors.locationType}
          </p>
        ) : null}

        {locationType ? (
          <div className="space-y-3 rounded-2xl border border-line bg-paper p-4">
            <label
              className="block text-sm font-medium text-ink"
              htmlFor="profile-default-location"
            >
              {locationType === 'campus'
                ? 'Campus hostel, block, or pickup area'
                : 'Outside-campus street, landmark, or address'}
            </label>
            {locationType === 'campus' ? (
              <>
                <input
                  id="profile-default-location"
                  type="text"
                  maxLength={MAX_LOCATION_LENGTH}
                  placeholder="e.g. Hostel 4 gate, Academic Block B entrance"
                  className="w-full rounded-xl border border-line bg-card px-4 py-3 text-sm"
                  value={locationText}
                  onChange={(event) => {
                    setLocationText(event.target.value)
                    if (fieldErrors.location) {
                      setFieldErrors((current) => ({ ...current, location: undefined }))
                    }
                  }}
                />
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-xs text-ink-muted">Common campus spots:</span>
                  {CAMPUS_PICKUP_SUGGESTIONS.map((spot) => (
                    <button
                      key={spot}
                      type="button"
                      className="rounded-full border border-sage/40 bg-card px-3 py-1 text-xs font-medium text-ink hover:bg-sage/10"
                      onClick={() => {
                        setLocationText(spot)
                        if (fieldErrors.location) {
                          setFieldErrors((current) => ({ ...current, location: undefined }))
                        }
                      }}
                    >
                      {spot}
                    </button>
                  ))}
                </div>
              </>
            ) : (
              <textarea
                id="profile-default-location"
                rows={3}
                maxLength={MAX_LOCATION_LENGTH}
                placeholder="e.g. Opposite East Gate, College Road, near Central Pharmacy"
                className="w-full rounded-xl border border-line bg-card px-4 py-3 text-sm"
                value={locationText}
                onChange={(event) => {
                  setLocationText(event.target.value)
                  if (fieldErrors.location) {
                    setFieldErrors((current) => ({ ...current, location: undefined }))
                  }
                }}
              />
            )}
            {fieldErrors.location ? (
              <p className="text-xs text-red-700" role="alert">
                {fieldErrors.location}
              </p>
            ) : null}
          </div>
        ) : null}
      </div>

      {submitError ? (
        <p className="text-sm text-red-700" role="alert">
          {submitError}
        </p>
      ) : null}

      <div className="flex flex-wrap gap-3">
        <Button type="submit" disabled={saving}>
          {saving
            ? 'Saving details…'
            : mode === 'complete'
              ? 'Save and continue'
              : 'Save changes'}
        </Button>
        {onCancel ? (
          <Button
            type="button"
            variant="ghost"
            disabled={saving}
            onClick={onCancel}
          >
            Cancel
          </Button>
        ) : null}
      </div>
    </form>
  )
}
