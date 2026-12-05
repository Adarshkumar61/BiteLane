import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ClipboardEvent,
  type FormEvent,
} from 'react'
import { useAuth, type PhoneAuthMode } from '@/auth/AuthContext'
import { Button, buttonClassName } from '@/components/ui/Button'

type PhoneOtpFormProps = {
  mode: PhoneAuthMode
  fullName?: string
  beforeRequestOtp?: () => string | null
  onVerified: () => void
}

const OTP_LENGTH = 6
const DEFAULT_RESEND_COOLDOWN_SECONDS = 30
const MAX_RESEND_COOLDOWN_SECONDS = 600

function getRateLimitCooldownSeconds(message: string): number {
  const minuteMatch =
    /(?:^|[^0-9-])(\d+)\s*(?:minutes?|mins?|m)(?=$|[^a-z0-9])/i.exec(message)
  const secondMatch =
    /(?:^|[^0-9-])(\d+)\s*(?:seconds?|secs?|s)(?=$|[^a-z0-9])/i.exec(message)
  const minutes = minuteMatch ? Number(minuteMatch[1]) : 0
  const seconds = secondMatch ? Number(secondMatch[1]) : 0
  const totalSeconds = minutes * 60 + seconds

  if (!Number.isFinite(totalSeconds) || totalSeconds <= 0) {
    return DEFAULT_RESEND_COOLDOWN_SECONDS
  }
  return Math.min(totalSeconds, MAX_RESEND_COOLDOWN_SECONDS)
}

function extractErrorMessage(error: unknown): string {
  if (error instanceof Error) {
    return error.message
  }
  if (
    typeof error === 'object' &&
    error !== null &&
    'message' in error &&
    typeof error.message === 'string'
  ) {
    return error.message
  }
  return ''
}

function isRateLimitErrorMessage(normalized: string): boolean {
  return (
    normalized.includes('rate limit') ||
    normalized.includes('too many') ||
    normalized.includes('429') ||
    normalized.includes('security purposes') ||
    normalized.includes('only request this after')
  )
}

function getPhoneAuthError(error: unknown, mode: PhoneAuthMode): string {
  const message = extractErrorMessage(error)
  const normalized = message.toLowerCase()

  if (normalized.includes('expired')) {
    return 'That code has expired. Request a new code and try again.'
  }
  if (normalized.includes('invalid') || normalized.includes('token')) {
    return 'That code is not valid. Check it and try again, or request a new code.'
  }
  if (isRateLimitErrorMessage(normalized)) {
    return 'Too many attempts. Please wait a little before trying again.'
  }
  if (
    normalized.includes('fetch') ||
    normalized.includes('network') ||
    normalized.includes('internet')
  ) {
    return 'We could not reach the authentication service. Check your connection and try again.'
  }
  if (
    normalized.includes('already registered') ||
    normalized.includes('already exists') ||
    normalized.includes('already been registered') ||
    normalized.includes('already associated') ||
    normalized.includes('duplicate key') ||
    normalized.includes('unique constraint') ||
    normalized.includes('23505') ||
    normalized.includes('uq_profiles_verified_phone_key')
  ) {
    return mode === 'link'
      ? 'This mobile number could not be linked because it may already be associated with another account.'
      : 'This number may already belong to an account. Sign in with that account first, then verify the number from your account page.'
  }
  if (
    normalized.includes('database error') ||
    normalized.includes('unexpected_failure') ||
    normalized.includes('sqlstate') ||
    normalized.includes('postgres') ||
    normalized.includes('constraint')
  ) {
    return mode === 'link'
      ? 'We could not verify and link this mobile number right now. If it belongs to another account, it cannot be linked here.'
      : 'We could not complete phone verification for this number right now. If you already have an account, sign in to it first, or try again.'
  }
  return message || 'We could not complete phone verification. Please try again.'
}

const INDIAN_MOBILE_PATTERN = /^[6-9][0-9]{9}$/

function normalizeIndianMobile(value: string): string | null {
  const trimmed = value.trim()
  if (!trimmed || !/^\+?[0-9()\s-]+$/.test(trimmed)) {
    return null
  }

  const hasPlus = trimmed.startsWith('+')
  const digits = trimmed.replace(/\D/g, '')

  let national: string | null = null
  if (hasPlus) {
    if (digits.length === 12 && digits.startsWith('91')) {
      national = digits.slice(2)
    }
  } else if (digits.length === 10) {
    national = digits
  } else if (digits.length === 11 && digits.startsWith('0')) {
    national = digits.slice(1)
  } else if (digits.length === 12 && digits.startsWith('91')) {
    national = digits.slice(2)
  }

  return national && INDIAN_MOBILE_PATTERN.test(national) ? national : null
}

export function PhoneOtpForm({
  mode,
  fullName,
  beforeRequestOtp,
  onVerified,
}: PhoneOtpFormProps) {
  const { requestPhoneOtp, verifyPhoneOtp, isConfigured } = useAuth()
  const [phoneInput, setPhoneInput] = useState('')
  const [otp, setOtp] = useState<string[]>(Array(OTP_LENGTH).fill(''))
  const [stage, setStage] = useState<'phone' | 'code'>('phone')
  const [error, setError] = useState<string | null>(null)
  const [sending, setSending] = useState(false)
  const [verifying, setVerifying] = useState(false)
  const [resendAvailableAt, setResendAvailableAt] = useState(0)
  const [now, setNow] = useState(0)
  const inputRefs = useRef<Array<HTMLInputElement | null>>([])
  const isMountedRef = useRef(true)
  const sendingRef = useRef(false)
  const verifyingRef = useRef(false)
  const hasVerifiedRef = useRef(false)
  const otpAbortControllerRef = useRef<AbortController | null>(null)
  const otpListenerSeqRef = useRef(0)
  const requestReadyForSeqRef = useRef<number | null>(null)
  const pendingAutofillRef = useRef<{ seq: number; code: string } | null>(null)
  const normalizedNationalNumber = normalizeIndianMobile(phoneInput)
  const phone = normalizedNationalNumber ? `+91${normalizedNationalNumber}` : ''
  const trimmedPhoneInput = phoneInput.trim()
  const enteredDigitsCount = trimmedPhoneInput.replace(/\D/g, '').length
  const hasInvalidPhoneInput =
    Boolean(trimmedPhoneInput) &&
    normalizedNationalNumber === null &&
    (enteredDigitsCount >= 10 || !/^\+?[0-9()\s-]+$/.test(trimmedPhoneInput))
  const secondsUntilResend = Math.max(
    0,
    Math.ceil((resendAvailableAt - now) / 1000),
  )

  const abortOtpListener = useCallback(() => {
    otpListenerSeqRef.current += 1
    requestReadyForSeqRef.current = null
    pendingAutofillRef.current = null
    if (otpAbortControllerRef.current) {
      otpAbortControllerRef.current.abort()
      otpAbortControllerRef.current = null
    }
  }, [])

  useEffect(() => {
    isMountedRef.current = true
    return () => {
      isMountedRef.current = false
      abortOtpListener()
    }
  }, [abortOtpListener])

  useEffect(() => {
    if (stage !== 'code') {
      return
    }

    inputRefs.current[0]?.focus()
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [stage])

  async function submitOtpCode(codeToVerify: string, targetPhone: string) {
    if (
      verifyingRef.current ||
      hasVerifiedRef.current ||
      codeToVerify.length !== OTP_LENGTH
    ) {
      return
    }

    verifyingRef.current = true
    setError(null)
    setVerifying(true)
    try {
      await verifyPhoneOtp(targetPhone, codeToVerify, mode)
      if (!isMountedRef.current) {
        return
      }
      hasVerifiedRef.current = true
      abortOtpListener()
      onVerified()
    } catch (caught: unknown) {
      if (!isMountedRef.current) {
        return
      }
      setError(getPhoneAuthError(caught, mode))
    } finally {
      verifyingRef.current = false
      if (isMountedRef.current) {
        setVerifying(false)
      }
    }
  }

  function prepareWebOtpListener(targetPhone: string): number {
    if (
      typeof window === 'undefined' ||
      !('OTPCredential' in window) ||
      !navigator.credentials?.get
    ) {
      return 0
    }

    const controller = new AbortController()
    const listenerSeq = ++otpListenerSeqRef.current
    otpAbortControllerRef.current = controller
    const options = {
      otp: { transport: ['sms'] },
      signal: controller.signal,
    } as CredentialRequestOptions & { otp: { transport: string[] } }

    void navigator.credentials
      .get(options)
      .then((credential) => {
        if (
          !isMountedRef.current ||
          controller.signal.aborted ||
          otpListenerSeqRef.current !== listenerSeq
        ) {
          return
        }
        if (
          credential &&
          'code' in credential &&
          typeof credential.code === 'string'
        ) {
          const digits = credential.code.replace(/\D/g, '').slice(0, OTP_LENGTH)
          if (digits.length !== OTP_LENGTH) {
            return
          }
          setOtp(Array.from({ length: OTP_LENGTH }, (_, index) => digits[index] ?? ''))
          if (requestReadyForSeqRef.current === listenerSeq) {
            void submitOtpCode(digits, targetPhone)
          } else {
            pendingAutofillRef.current = { seq: listenerSeq, code: digits }
          }
        }
      })
      .catch(() => {
        // WebOTP is optional (unsupported browser, abort, or user dismissal);
        // the six manual code fields remain available.
      })

    return listenerSeq
  }

  async function requestCode() {
    if (sendingRef.current || verifyingRef.current || !normalizedNationalNumber) {
      if (hasInvalidPhoneInput) {
        setError(
          'Enter a valid 10-digit Indian mobile number (with optional +91 or 0 prefix) starting with 6, 7, 8, or 9.',
        )
      }
      return
    }

    const preflightError = beforeRequestOtp?.()
    if (preflightError) {
      setError(preflightError)
      return
    }

    sendingRef.current = true
    setError(null)
    setSending(true)
    abortOtpListener()
    hasVerifiedRef.current = false
    const trimmedFullName = (fullName ?? '').trim()
    const listenerSeq = prepareWebOtpListener(phone)

    try {
      await requestPhoneOtp(
        phone,
        mode,
        mode === 'sign-up'
          ? { fullName: trimmedFullName }
          : undefined,
      )
      if (!isMountedRef.current) {
        abortOtpListener()
        return
      }
      setOtp(Array(OTP_LENGTH).fill(''))
      setStage('code')
      const issuedAt = Date.now()
      setNow(issuedAt)
      setResendAvailableAt(issuedAt + DEFAULT_RESEND_COOLDOWN_SECONDS * 1000)

      if (listenerSeq !== 0 && otpListenerSeqRef.current === listenerSeq) {
        requestReadyForSeqRef.current = listenerSeq
        const bufferedAutofill = pendingAutofillRef.current
        if (bufferedAutofill && bufferedAutofill.seq === listenerSeq) {
          pendingAutofillRef.current = null
          setOtp(
            Array.from(
              { length: OTP_LENGTH },
              (_, index) => bufferedAutofill.code[index] ?? '',
            ),
          )
          void submitOtpCode(bufferedAutofill.code, phone)
        }
      }
    } catch (caught: unknown) {
      abortOtpListener()
      if (!isMountedRef.current) {
        return
      }
      const message = extractErrorMessage(caught)
      const normalized = message.toLowerCase()
      if (stage === 'code' && isRateLimitErrorMessage(normalized)) {
        const throttledAt = Date.now()
        const cooldownSeconds = getRateLimitCooldownSeconds(message)
        setNow(throttledAt)
        setResendAvailableAt(throttledAt + cooldownSeconds * 1000)
      }
      setError(getPhoneAuthError(caught, mode))
    } finally {
      sendingRef.current = false
      if (isMountedRef.current) {
        setSending(false)
      }
    }
  }

  async function sendCode(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    await requestCode()
  }

  async function verifyCode(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    await submitOtpCode(otp.join(''), phone)
  }

  function updateOtp(index: number, value: string) {
    const digits = value.replace(/\D/g, '')
    if (!digits) {
      setOtp((current) => current.map((digit, position) => (
        position === index ? '' : digit
      )))
      return
    }

    const enteredDigits = digits.slice(0, OTP_LENGTH - index)
    setOtp((current) => {
      const next = [...current]
      enteredDigits.split('').forEach((digit, offset) => {
        next[index + offset] = digit
      })
      return next
    })
    inputRefs.current[Math.min(index + enteredDigits.length, OTP_LENGTH - 1)]?.focus()
  }

  function pasteOtp(event: ClipboardEvent<HTMLInputElement>) {
    event.preventDefault()
    const digits = event.clipboardData
      .getData('text')
      .replace(/\D/g, '')
      .slice(0, OTP_LENGTH)
    if (digits) {
      setOtp(Array.from({ length: OTP_LENGTH }, (_, index) => digits[index] ?? ''))
      inputRefs.current[Math.min(digits.length, OTP_LENGTH - 1)]?.focus()
    }
  }

  function useAnotherNumber() {
    abortOtpListener()
    hasVerifiedRef.current = false
    setStage('phone')
    setPhoneInput('')
    setOtp(Array(OTP_LENGTH).fill(''))
    setError(null)
    setResendAvailableAt(0)
  }

  return (
    <div className="space-y-5">
      {stage === 'phone' ? (
        <form className="space-y-5" onSubmit={(event) => void sendCode(event)} noValidate>
          <label className="block text-sm font-medium" htmlFor="mobile-number">
            Mobile number
            <span className="mt-2 flex rounded-xl border border-line bg-card focus-within:outline focus-within:outline-2 focus-within:outline-chili">
              <span className="flex items-center border-r border-line px-4 text-ink-muted">
                +91
              </span>
              <input
                id="mobile-number"
                className="min-w-0 flex-1 rounded-r-xl bg-transparent px-4 py-3 outline-none"
                type="tel"
                name="tel"
                inputMode="tel"
                autoComplete="tel-national"
                autoCapitalize="none"
                autoCorrect="off"
                spellCheck={false}
                enterKeyHint="send"
                placeholder="98765 43210"
                required
                aria-invalid={hasInvalidPhoneInput}
                value={phoneInput}
                onChange={(event) => {
                  setPhoneInput(event.target.value)
                  if (error) {
                    setError(null)
                  }
                }}
              />
            </span>
          </label>
          <p className="-mt-3 text-sm text-ink-muted">
            Enter your 10-digit Indian mobile number. We will send a six-digit verification code by SMS.
          </p>
          {hasInvalidPhoneInput ? (
            <p className="text-sm text-red-700" role="alert">
              Enter a valid 10-digit Indian mobile number (with optional +91 or 0 prefix) starting with 6, 7, 8, or 9.
            </p>
          ) : null}
          {error && !hasInvalidPhoneInput ? (
            <p className="text-sm text-red-700" role="alert">
              {error}
            </p>
          ) : null}
          {!isConfigured ? (
            <p className="text-sm text-red-700" role="alert">
              Configure Supabase Auth to enable phone verification.
            </p>
          ) : null}
          <Button
            className="w-full sm:w-auto"
            type="submit"
            disabled={sending || !isConfigured || !normalizedNationalNumber}
          >
            {sending ? 'Sending code…' : 'Send OTP'}
          </Button>
        </form>
      ) : (
        <form className="space-y-5" onSubmit={(event) => void verifyCode(event)}>
          <p className="text-sm text-ink-muted" role="status">
            Enter the six-digit code sent to <strong>+91 {normalizedNationalNumber}</strong>.
          </p>
          <div
            className="flex justify-between gap-2"
            role="group"
            aria-label="Six-digit verification code"
          >
            {Array.from({ length: OTP_LENGTH }, (_, index) => (
              <input
                key={index}
                ref={(element) => {
                  inputRefs.current[index] = element
                }}
                aria-label={`Digit ${index + 1} of ${OTP_LENGTH}`}
                className="h-12 w-11 rounded-xl border border-line bg-card text-center text-xl font-semibold focus:border-chili focus:outline-none focus:ring-2 focus:ring-chili/30 sm:h-14 sm:w-12"
                type="text"
                inputMode="numeric"
                autoComplete={index === 0 ? 'one-time-code' : 'off'}
                pattern="[0-9]*"
                maxLength={OTP_LENGTH}
                value={otp[index]}
                onChange={(event) => updateOtp(index, event.target.value)}
                onPaste={pasteOtp}
                onKeyDown={(event) => {
                  if (event.key === 'Backspace' && !otp[index] && index > 0) {
                    setOtp((current) => current.map((digit, position) => (
                      position === index - 1 ? '' : digit
                    )))
                    inputRefs.current[index - 1]?.focus()
                  }
                }}
              />
            ))}
          </div>
          <p className="text-sm text-ink-muted">
            Codes expire according to the authentication provider settings. If yours
            expires, request another code.
          </p>
          {error ? <p className="text-sm text-red-700" role="alert">{error}</p> : null}
          <div className="flex flex-wrap items-center gap-3">
            <Button type="submit" disabled={verifying || otp.join('').length !== OTP_LENGTH}>
              {verifying ? 'Verifying…' : 'Verify and continue'}
            </Button>
            <Button
              variant="ghost"
              disabled={sending || verifying || secondsUntilResend > 0}
              onClick={() => void requestCode()}
            >
              {sending
                ? 'Sending…'
                : secondsUntilResend > 0
                  ? `Resend in ${secondsUntilResend}s`
                  : 'Resend code'}
            </Button>
          </div>
          <button
            className={buttonClassName('ghost', 'px-3 py-1')}
            type="button"
            disabled={sending || verifying}
            onClick={useAnotherNumber}
          >
            Use another number
          </button>
        </form>
      )}
    </div>
  )
}
