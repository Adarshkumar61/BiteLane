import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Store, UtensilsCrossed, Flame } from 'lucide-react'
import { Link } from 'react-router-dom'
import { useAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import {
  fetchMyOnboardingApplications,
  patchOnboardingApplication,
  startOrResumeOnboarding,
  uploadOnboardingFssaiDocument,
} from '@/lib/api'
import { VENDOR_TYPE_OPTIONS } from '@/lib/vendor-types'
import type { FssaiMode, RestaurantApplication, VendorType } from '@/types'

type WizardStep = 'person' | 'shop' | 'fssai' | 'tax' | 'menu' | 'agreement' | 'status'
type Lang = 'en' | 'hi'

const STEPS: WizardStep[] = ['person', 'shop', 'fssai', 'tax', 'menu', 'agreement', 'status']

const VENDOR_TYPE_ICONS: Record<VendorType, typeof Store> = {
  shop: Store,
  restaurant: UtensilsCrossed,
  street_food: Flame,
}

const COPY: Record<
  Lang,
  {
    title: string
    needInvite: string
    stepLabels: Record<WizardStep, string>
    next: string
    back: string
    saving: string
    submit: string
    personTitle: string
    ownerName: string
    phone: string
    shopTitle: string
    businessName: string
    address: string
    description: string
    fssaiTitle: string
    fssaiOptA: string
    fssaiOptB: string
    fssaiOptC: string
    fssaiNum: string
    fssaiHolder: string
    uploadDoc: string
    taxTitle: string
    panLabel: string
    gstLabel: string
    menuTitle: string
    itemName: string
    itemPrice: string
    agreementTitle: string
    agreementAccept: string
    statusTitle: string
  }
> = {
  en: {
    title: 'Vendor onboarding',
    needInvite: 'An admin invite link is required to start vendor onboarding.',
    stepLabels: {
      person: '1. Person',
      shop: '2. Shop',
      fssai: '3. FSSAI',
      tax: '4. PAN / GSTIN',
      menu: '5. Menu',
      agreement: '6. Agreement',
      status: '7. Status',
    },
    next: 'Save & Continue',
    back: 'Back',
    saving: 'Saving…',
    submit: 'Submit Application',
    personTitle: 'Who owns this business?',
    ownerName: 'Owner full name',
    phone: 'Phone number',
    shopTitle: 'Shop or kitchen details',
    businessName: 'Business name',
    address: 'Address / campus location',
    description: 'Short description (optional)',
    fssaiTitle: 'FSSAI food safety compliance',
    fssaiOptA: 'I have a 14-digit FSSAI number + certificate',
    fssaiOptB: 'I have a Street Vending Certificate',
    fssaiOptC: 'Help me apply for FSSAI',
    fssaiNum: '14-digit FSSAI number',
    fssaiHolder: 'Certificate holder name',
    uploadDoc: 'Upload certificate (PDF, JPG, or PNG, max 5 MB)',
    taxTitle: 'Tax details (PAN & optional GSTIN)',
    panLabel: 'PAN number (encrypted)',
    gstLabel: 'GSTIN (optional)',
    menuTitle: 'Add your first menu item',
    itemName: 'Item name',
    itemPrice: 'Price (₹)',
    agreementTitle: 'Commission agreement',
    agreementAccept: 'I accept BiteLane terms and the commission rate above.',
    statusTitle: 'Application status',
  },
  hi: {
    title: 'विक्रेता पंजीकरण (Onboarding)',
    needInvite: 'नया पंजीकरण शुरू करने के लिए एडमिन का आमंत्रण लिंक ज़रूरी है।',
    stepLabels: {
      person: '1. व्यक्ति',
      shop: '2. दुकान',
      fssai: '3. FSSAI',
      tax: '4. PAN / GSTIN',
      menu: '5. मेन्यू',
      agreement: '6. समझौता',
      status: '7. स्थिति',
    },
    next: 'सेव करें और आगे बढ़ें',
    back: 'पीछे',
    saving: 'सेव हो रहा है…',
    submit: 'आवेदन जमा करें',
    personTitle: 'व्यवसाय के मालिक की जानकारी',
    ownerName: 'मालिक का पूरा नाम',
    phone: 'फ़ोन नंबर',
    shopTitle: 'दुकान या रसोई का विवरण',
    businessName: 'दुकान / रेस्टोरेंट का नाम',
    address: 'पता / कैंपस स्थान',
    description: 'संक्षिप्त विवरण (वैकल्पिक)',
    fssaiTitle: 'FSSAI खाद्य सुरक्षा प्रमाण',
    fssaiOptA: 'मेरे पास 14-अंकों का FSSAI नंबर + प्रमाणपत्र है',
    fssaiOptB: 'मेरे पास स्ट्रीट वेंडिंग प्रमाणपत्र है',
    fssaiOptC: 'FSSAI आवेदन में मेरी मदद करें',
    fssaiNum: '14-अंकों का FSSAI नंबर',
    fssaiHolder: 'प्रमाणपत्र धारक का नाम',
    uploadDoc: 'प्रमाणपत्र अपलोड करें (PDF, JPG, या PNG, अधिकतम 5 MB)',
    taxTitle: 'कर विवरण (PAN और वैकल्पिक GSTIN)',
    panLabel: 'PAN नंबर (एन्क्रिप्टेड)',
    gstLabel: 'GSTIN (वैकल्पिक)',
    menuTitle: 'अपना पहला मेन्यू आइटम जोड़ें',
    itemName: 'आइटम का नाम',
    itemPrice: 'कीमत (₹)',
    agreementTitle: 'कमीशन समझौता',
    agreementAccept: 'मैं BiteLane की शर्तों और ऊपर दी गई कमीशन दर को स्वीकार करता/करती हूँ।',
    statusTitle: 'आवेदन की स्थिति',
  },
}

function readInviteFromHash(): string | null {
  if (typeof window === 'undefined') return null
  const hash = window.location.hash.replace(/^#/, '')
  if (!hash) return null
  const params = new URLSearchParams(hash)
  const token = params.get('invite')?.trim()
  return token || null
}

export function RestaurantApplicationPage() {
  const { session } = useAuth()
  const queryClient = useQueryClient()
  const userId = session?.user.id ?? 'anonymous'

  const [lang, setLang] = useState<Lang>('en')
  const [step, setStep] = useState<WizardStep>('person')
  const [draft, setDraft] = useState<RestaurantApplication | null>(null)
  const [inviteError, setInviteError] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  // Form fields
  const [ownerFullName, setOwnerFullName] = useState('')
  const [phone, setPhone] = useState('')
  const [vendorType, setVendorType] = useState<VendorType>('restaurant')
  const [name, setName] = useState('')
  const [address, setAddress] = useState('')
  const [description, setDescription] = useState('')
  const [fssaiMode, setFssaiMode] = useState<FssaiMode | null>(null)
  const [fssaiNumber, setFssaiNumber] = useState('')
  const [fssaiHolderName, setFssaiHolderName] = useState('')
  const [panNumber, setPanNumber] = useState('')
  const [gstNumber, setGstNumber] = useState('')
  const [itemName, setItemName] = useState('')
  const [itemPrice, setItemPrice] = useState('')
  const [acceptAgreement, setAcceptAgreement] = useState(false)

  const mineQuery = useQuery({
    queryKey: ['onboarding', userId, 'mine'],
    queryFn: ({ signal }) => fetchMyOnboardingApplications({ signal }),
    enabled: Boolean(session?.user.id),
    retry: false,
  })

  function hydrateFromDraft(app: RestaurantApplication) {
    setDraft(app)
    if (app.preferred_language === 'hi' || app.preferred_language === 'en') {
      setLang(app.preferred_language)
    }
    if (app.onboarding_step && STEPS.includes(app.onboarding_step as WizardStep)) {
      setStep(app.onboarding_step as WizardStep)
    }
    setOwnerFullName(app.owner_full_name ?? '')
    setPhone(app.phone ?? '')
    if (app.vendor_type) setVendorType(app.vendor_type)
    setName(app.name.startsWith('Draft Vendor ') ? '' : app.name)
    setAddress(app.address ?? '')
    setDescription(app.description ?? '')
    if (app.fssai_mode) setFssaiMode(app.fssai_mode)
    setFssaiNumber(app.fssai_number ?? '')
    setFssaiHolderName(app.fssai_holder_name ?? '')
    setGstNumber(app.gst_number ?? '')
    setAcceptAgreement(Boolean(app.agreement_accepted_at))
  }

  useEffect(() => {
    const token = readInviteFromHash()
    if (!token || !session?.user.id || draft) return
    let cancelled = false
    startOrResumeOnboarding({ invite_token: token, preferred_language: lang })
      .then((app) => {
        if (!cancelled) {
          hydrateFromDraft(app)
          void queryClient.invalidateQueries({ queryKey: ['onboarding', userId, 'mine'] })
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setInviteError(err instanceof Error ? err.message : 'Invalid invite link.')
        }
      })
    return () => {
      cancelled = true
    }
  }, [session?.user.id])

  useEffect(() => {
    if (draft || !mineQuery.data || mineQuery.data.length === 0) return
    const active = mineQuery.data.find((entry) => entry.status !== 'rejected') ?? mineQuery.data[0]
    if (active) hydrateFromDraft(active)
  }, [mineQuery.data, draft])

  const t = COPY[lang]
  const commissionPct = vendorType === 'shop' ? 5 : 8

  async function saveAndGo(nextStep: WizardStep, extra: Record<string, unknown> = {}) {
    if (!draft) return
    setError(null)
    setSaving(true)
    try {
      const updated = await patchOnboardingApplication(draft.id, {
        preferred_language: lang,
        onboarding_step: nextStep,
        ...extra,
      })
      hydrateFromDraft(updated)
      setStep(nextStep)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save step.')
    } finally {
      setSaving(false)
    }
  }

  async function handleFssaiUpload(file: File) {
    if (!draft) return
    setError(null)
    setSaving(true)
    try {
      const updated = await uploadOnboardingFssaiDocument(draft.id, file)
      hydrateFromDraft(updated)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Document upload failed.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <AppShell>
      <Container className="max-w-xl py-8 sm:py-12">
        <div className="flex items-center justify-between gap-3">
          <h1 className="font-display text-2xl font-bold sm:text-3xl">{t.title}</h1>
          <div className="flex rounded-xl border border-line bg-card p-1 text-xs font-semibold">
            <button
              type="button"
              className={`rounded-lg px-2.5 py-1 ${lang === 'en' ? 'bg-accent text-white' : 'text-ink-muted'}`}
              onClick={() => setLang('en')}
            >
              EN
            </button>
            <button
              type="button"
              className={`rounded-lg px-2.5 py-1 ${lang === 'hi' ? 'bg-accent text-white' : 'text-ink-muted'}`}
              onClick={() => setLang('hi')}
            >
              हिं
            </button>
          </div>
        </div>

        {inviteError ? (
          <p className="mt-4 rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-700" role="alert">
            {inviteError}
          </p>
        ) : null}

        {!draft && !mineQuery.isPending && !inviteError ? (
          <div className="mt-6 rounded-2xl border border-line bg-card p-6">
            <p className="text-sm text-ink-muted">{t.needInvite}</p>
            <Link className={`${buttonClassName('ghost')} mt-4`} to="/account">
              Back to Account
            </Link>
          </div>
        ) : null}

        {draft ? (
          <div className="mt-6 space-y-5">
            <div className="flex flex-wrap gap-1.5">
              {STEPS.map((s) => (
                <button
                  key={s}
                  type="button"
                  onClick={() => setStep(s)}
                  className={`rounded-full px-3 py-1 text-xs font-medium ${
                    step === s
                      ? 'bg-accent text-white'
                      : 'border border-line bg-paper text-ink-muted'
                  }`}
                >
                  {t.stepLabels[s]}
                </button>
              ))}
            </div>

            {error ? (
              <p className="rounded-xl border border-red-200 bg-red-50 p-3 text-sm text-red-700" role="alert">
                {error}
              </p>
            ) : null}

            <div className="rounded-2xl border border-line bg-card p-6 space-y-4">
              {step === 'person' ? (
                <>
                  <h2 className="font-display text-xl font-semibold">{t.personTitle}</h2>
                  <label className="block text-sm">
                    <span className="font-medium">{t.ownerName}</span>
                    <input
                      className="mt-1 w-full rounded-xl border border-line bg-paper px-3 py-3 text-base"
                      value={ownerFullName}
                      onChange={(e) => setOwnerFullName(e.target.value)}
                    />
                  </label>
                  <label className="block text-sm">
                    <span className="font-medium">{t.phone}</span>
                    <input
                      className="mt-1 w-full rounded-xl border border-line bg-paper px-3 py-3 text-base"
                      value={phone}
                      onChange={(e) => setPhone(e.target.value)}
                    />
                  </label>
                  <Button
                    className="w-full py-3 text-base"
                    disabled={saving || !ownerFullName.trim()}
                    onClick={() =>
                      void saveAndGo('shop', {
                        owner_full_name: ownerFullName.trim(),
                        phone: phone.trim() || undefined,
                      })
                    }
                  >
                    {saving ? t.saving : t.next}
                  </Button>
                </>
              ) : null}

              {step === 'shop' ? (
                <>
                  <h2 className="font-display text-xl font-semibold">{t.shopTitle}</h2>
                  <div className="grid gap-2 sm:grid-cols-3">
                    {VENDOR_TYPE_OPTIONS.map((opt) => {
                      const Icon = VENDOR_TYPE_ICONS[opt.value]
                      const selected = vendorType === opt.value
                      return (
                        <button
                          key={opt.value}
                          type="button"
                          onClick={() => setVendorType(opt.value)}
                          className={`rounded-xl border p-3 text-left ${
                            selected ? 'border-accent bg-accent/10' : 'border-line bg-paper'
                          }`}
                        >
                          <Icon className="h-4 w-4 text-accent" />
                          <p className="mt-1 text-sm font-semibold">{opt.label}</p>
                        </button>
                      )
                    })}
                  </div>
                  <label className="block text-sm">
                    <span className="font-medium">{t.businessName}</span>
                    <input
                      className="mt-1 w-full rounded-xl border border-line bg-paper px-3 py-3 text-base"
                      value={name}
                      onChange={(e) => setName(e.target.value)}
                    />
                  </label>
                  <label className="block text-sm">
                    <span className="font-medium">{t.address}</span>
                    <input
                      className="mt-1 w-full rounded-xl border border-line bg-paper px-3 py-3 text-base"
                      value={address}
                      onChange={(e) => setAddress(e.target.value)}
                    />
                  </label>
                  <label className="block text-sm">
                    <span className="font-medium">{t.description}</span>
                    <input
                      className="mt-1 w-full rounded-xl border border-line bg-paper px-3 py-3 text-base"
                      value={description}
                      onChange={(e) => setDescription(e.target.value)}
                    />
                  </label>
                  <div className="flex gap-2">
                    <Button variant="ghost" onClick={() => setStep('person')}>
                      {t.back}
                    </Button>
                    <Button
                      className="flex-1 py-3 text-base"
                      disabled={saving || !name.trim()}
                      onClick={() =>
                        void saveAndGo('fssai', {
                          vendor_type: vendorType,
                          name: name.trim(),
                          address: address.trim() || null,
                          description: description.trim() || null,
                        })
                      }
                    >
                      {saving ? t.saving : t.next}
                    </Button>
                  </div>
                </>
              ) : null}

              {step === 'fssai' ? (
                <>
                  <h2 className="font-display text-xl font-semibold">{t.fssaiTitle}</h2>
                  <div className="space-y-2">
                    {(
                      [
                        ['fssai_number', t.fssaiOptA],
                        ['street_vending_cert', t.fssaiOptB],
                        ['help_apply', t.fssaiOptC],
                      ] as Array<[FssaiMode, string]>
                    ).map(([mode, label]) => (
                      <button
                        key={mode}
                        type="button"
                        onClick={() => setFssaiMode(mode)}
                        className={`w-full rounded-xl border p-3.5 text-left text-sm font-medium ${
                          fssaiMode === mode ? 'border-accent bg-accent/10' : 'border-line bg-paper'
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                  {fssaiMode === 'fssai_number' ? (
                    <label className="block text-sm">
                      <span className="font-medium">{t.fssaiNum}</span>
                      <input
                        className="mt-1 w-full rounded-xl border border-line bg-paper px-3 py-3 text-base"
                        value={fssaiNumber}
                        onChange={(e) => setFssaiNumber(e.target.value)}
                      />
                    </label>
                  ) : null}
                  {fssaiMode === 'fssai_number' || fssaiMode === 'street_vending_cert' ? (
                    <>
                      <label className="block text-sm">
                        <span className="font-medium">{t.fssaiHolder}</span>
                        <input
                          className="mt-1 w-full rounded-xl border border-line bg-paper px-3 py-3 text-base"
                          value={fssaiHolderName}
                          onChange={(e) => setFssaiHolderName(e.target.value)}
                        />
                      </label>
                      <label className="block text-sm">
                        <span className="font-medium">{t.uploadDoc}</span>
                        <input
                          type="file"
                          accept=".pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png"
                          className="mt-1 block w-full text-sm"
                          onChange={(e) => {
                            const f = e.target.files?.[0]
                            if (f) void handleFssaiUpload(f)
                          }}
                        />
                      </label>
                      {draft.fssai_doc_path ? (
                        <p className="text-xs text-sage">Document uploaded.</p>
                      ) : null}
                    </>
                  ) : null}
                  <div className="flex gap-2">
                    <Button variant="ghost" onClick={() => setStep('shop')}>
                      {t.back}
                    </Button>
                    <Button
                      className="flex-1 py-3 text-base"
                      disabled={saving || !fssaiMode}
                      onClick={() =>
                        void saveAndGo('tax', {
                          fssai_mode: fssaiMode,
                          fssai_number: fssaiMode === 'fssai_number' ? fssaiNumber.trim() || undefined : undefined,
                          fssai_holder_name: fssaiHolderName.trim() || undefined,
                        })
                      }
                    >
                      {saving ? t.saving : t.next}
                    </Button>
                  </div>
                </>
              ) : null}

              {step === 'tax' ? (
                <>
                  <h2 className="font-display text-xl font-semibold">{t.taxTitle}</h2>
                  {draft.pan_masked ? (
                    <p className="text-xs text-ink-muted">Saved PAN: {draft.pan_masked}</p>
                  ) : null}
                  <label className="block text-sm">
                    <span className="font-medium">{t.panLabel}</span>
                    <input
                      className="mt-1 w-full rounded-xl border border-line bg-paper px-3 py-3 text-base uppercase"
                      placeholder="ABCDE1234F"
                      value={panNumber}
                      onChange={(e) => setPanNumber(e.target.value)}
                    />
                  </label>
                  <label className="block text-sm">
                    <span className="font-medium">{t.gstLabel}</span>
                    <input
                      className="mt-1 w-full rounded-xl border border-line bg-paper px-3 py-3 text-base uppercase"
                      value={gstNumber}
                      onChange={(e) => setGstNumber(e.target.value)}
                    />
                  </label>
                  <div className="flex gap-2">
                    <Button variant="ghost" onClick={() => setStep('fssai')}>
                      {t.back}
                    </Button>
                    <Button
                      className="flex-1 py-3 text-base"
                      disabled={saving || (!panNumber.trim() && !draft.pan_masked)}
                      onClick={() =>
                        void saveAndGo('menu', {
                          pan_number: panNumber.trim() || undefined,
                          gst_number: gstNumber.trim() || undefined,
                        })
                      }
                    >
                      {saving ? t.saving : t.next}
                    </Button>
                  </div>
                </>
              ) : null}

              {step === 'menu' ? (
                <>
                  <h2 className="font-display text-xl font-semibold">{t.menuTitle}</h2>
                  <p className="text-xs text-ink-muted">
                    Items added: {draft.menu_item_count ?? 0}
                  </p>
                  <label className="block text-sm">
                    <span className="font-medium">{t.itemName}</span>
                    <input
                      className="mt-1 w-full rounded-xl border border-line bg-paper px-3 py-3 text-base"
                      value={itemName}
                      onChange={(e) => setItemName(e.target.value)}
                    />
                  </label>
                  <label className="block text-sm">
                    <span className="font-medium">{t.itemPrice}</span>
                    <input
                      type="number"
                      min="1"
                      step="1"
                      className="mt-1 w-full rounded-xl border border-line bg-paper px-3 py-3 text-base"
                      value={itemPrice}
                      onChange={(e) => setItemPrice(e.target.value)}
                    />
                  </label>
                  <div className="flex gap-2">
                    <Button variant="ghost" onClick={() => setStep('tax')}>
                      {t.back}
                    </Button>
                    <Button
                      className="flex-1 py-3 text-base"
                      disabled={
                        saving ||
                        ((draft.menu_item_count ?? 0) < 1 && (!itemName.trim() || !itemPrice.trim()))
                      }
                      onClick={() =>
                        void saveAndGo(
                          'agreement',
                          itemName.trim() && itemPrice.trim()
                            ? {
                                initial_item_name: itemName.trim(),
                                initial_item_price: itemPrice.trim(),
                              }
                            : {},
                        )
                      }
                    >
                      {saving ? t.saving : t.next}
                    </Button>
                  </div>
                </>
              ) : null}

              {step === 'agreement' ? (
                <>
                  <h2 className="font-display text-xl font-semibold">{t.agreementTitle}</h2>
                  <div className="rounded-xl border border-line bg-paper p-4 text-sm">
                    <p className="font-semibold">
                      Platform commission rate: {commissionPct}% ({vendorType})
                    </p>
                    <p className="mt-1 text-xs text-ink-muted">
                      Agreement version: 2026-12-v1
                    </p>
                  </div>
                  <label className="flex items-start gap-2.5 text-sm">
                    <input
                      type="checkbox"
                      checked={acceptAgreement}
                      onChange={(e) => setAcceptAgreement(e.target.checked)}
                      className="mt-1 h-4 w-4"
                    />
                    <span>{t.agreementAccept}</span>
                  </label>
                  <div className="flex gap-2">
                    <Button variant="ghost" onClick={() => setStep('menu')}>
                      {t.back}
                    </Button>
                    <Button
                      className="flex-1 py-3 text-base"
                      disabled={saving || !acceptAgreement}
                      onClick={() =>
                        void saveAndGo('status', {
                          accept_agreement: true,
                          agreement_version: '2026-12-v1',
                          submit: true,
                        })
                      }
                    >
                      {saving ? t.saving : t.submit}
                    </Button>
                  </div>
                </>
              ) : null}

              {step === 'status' ? (
                <>
                  <h2 className="font-display text-xl font-semibold">{t.statusTitle}</h2>
                  <dl className="space-y-2 text-sm">
                    <div className="flex justify-between">
                      <dt className="text-ink-muted">Application</dt>
                      <dd className="font-semibold capitalize">{draft.status}</dd>
                    </div>
                    <div className="flex justify-between">
                      <dt className="text-ink-muted">FSSAI</dt>
                      <dd className="font-semibold">{draft.fssai_status ?? 'not_started'}</dd>
                    </div>
                    <div className="flex justify-between">
                      <dt className="text-ink-muted">Commission</dt>
                      <dd className="font-semibold">{commissionPct}%</dd>
                    </div>
                  </dl>
                  <Link className={`${buttonClassName('primary')} w-full text-center`} to="/account">
                    Done
                  </Link>
                </>
              ) : null}
            </div>
          </div>
        ) : null}
      </Container>
    </AppShell>
  )
}
