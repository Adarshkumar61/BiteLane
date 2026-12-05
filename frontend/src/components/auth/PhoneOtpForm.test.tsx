import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useAuth, type AuthContextValue } from '@/auth/AuthContext'
import { PhoneOtpForm } from '@/components/auth/PhoneOtpForm'

vi.mock('@/auth/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/auth/AuthContext')>()
  return { ...actual, useAuth: vi.fn() }
})

const requestPhoneOtp = vi.fn<AuthContextValue['requestPhoneOtp']>()
const verifyPhoneOtp = vi.fn<AuthContextValue['verifyPhoneOtp']>()

function configureAuth() {
  const value: AuthContextValue = {
    session: null,
    loading: false,
    isConfigured: true,
    initializationError: null,
    requestPhoneOtp,
    verifyPhoneOtp,
    signOut: vi.fn(),
  }
  vi.mocked(useAuth).mockReturnValue(value)
}

async function enterPhoneAndRequestCode(user = userEvent.setup()) {
  fireEvent.change(screen.getByLabelText(/Mobile number/), {
    target: { value: '9876543210' },
  })
  await user.click(screen.getByRole('button', { name: 'Send OTP' }))
  expect(screen.getByRole('group', { name: 'Six-digit verification code' }))
    .toBeInTheDocument()
}

describe('PhoneOtpForm', () => {
  beforeEach(() => {
    configureAuth()
    requestPhoneOtp.mockReset()
    requestPhoneOtp.mockResolvedValue()
    verifyPhoneOtp.mockReset()
    verifyPhoneOtp.mockResolvedValue()
  })

  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    delete (window as unknown as Record<string, unknown>).OTPCredential
  })

  it('creates a phone account and accepts a pasted six-digit OTP', async () => {
    const onVerified = vi.fn()
    render(
      <PhoneOtpForm
        mode="sign-up"
        fullName="Asha Rao"
        onVerified={onVerified}
      />,
    )

    expect(screen.getByLabelText(/Mobile number/)).toHaveAttribute(
      'autocomplete',
      'tel-national',
    )

    await enterPhoneAndRequestCode()
    expect(requestPhoneOtp).toHaveBeenCalledWith(
      '+919876543210',
      'sign-up',
      { fullName: 'Asha Rao' },
    )

    const firstDigit = screen.getByLabelText('Digit 1 of 6')
    fireEvent.paste(firstDigit, {
      clipboardData: { getData: () => '123456' },
    })
    Array.from({ length: 6 }, (_, index) => {
      expect(screen.getByLabelText(`Digit ${index + 1} of 6`)).toHaveValue(
        String(index + 1),
      )
    })
    await userEvent.click(screen.getByRole('button', { name: 'Verify and continue' }))

    expect(verifyPhoneOtp).toHaveBeenCalledWith(
      '+919876543210',
      '123456',
      'sign-up',
    )
    expect(onVerified).toHaveBeenCalledOnce()
  })

  it('advances focus, reports an expired code, and permits another attempt', async () => {
    verifyPhoneOtp.mockRejectedValueOnce(new Error('OTP expired'))
    render(<PhoneOtpForm mode="sign-in" onVerified={vi.fn()} />)
    await enterPhoneAndRequestCode()

    const firstDigit = screen.getByLabelText('Digit 1 of 6')
    fireEvent.change(firstDigit, { target: { value: '1' } })
    expect(document.activeElement).toBe(screen.getByLabelText('Digit 2 of 6'))
    fireEvent.change(screen.getByLabelText('Digit 2 of 6'), {
      target: { value: '23456' },
    })
    await userEvent.click(screen.getByRole('button', { name: 'Verify and continue' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'That code has expired.',
    )
    expect(screen.getByRole('button', { name: 'Verify and continue' }))
      .toBeEnabled()
  })

  it('explains an invalid OTP and keeps verification retryable', async () => {
    verifyPhoneOtp.mockRejectedValueOnce(new Error('Invalid OTP'))
    render(<PhoneOtpForm mode="sign-in" onVerified={vi.fn()} />)
    await enterPhoneAndRequestCode()
    fireEvent.change(screen.getByLabelText('Digit 1 of 6'), {
      target: { value: '654321' },
    })
    await userEvent.click(screen.getByRole('button', { name: 'Verify and continue' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'That code is not valid.',
    )
    expect(screen.getByRole('button', { name: 'Verify and continue' }))
      .toBeEnabled()
  })

  it('limits resend requests and lets the customer switch numbers', async () => {
    vi.useFakeTimers()
    render(<PhoneOtpForm mode="sign-in" onVerified={vi.fn()} />)
    await act(async () => {
      fireEvent.change(screen.getByLabelText(/Mobile number/), {
        target: { value: '9876543210' },
      })
      fireEvent.click(screen.getByRole('button', { name: 'Send OTP' }))
    })

    const resend = screen.getByRole('button', { name: 'Resend in 30s' })
    expect(resend).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Use another number' }))
    expect(screen.getByLabelText(/Mobile number/)).toHaveValue('')

    await act(async () => {
      fireEvent.change(screen.getByLabelText(/Mobile number/), {
        target: { value: '9876543210' },
      })
      fireEvent.click(screen.getByRole('button', { name: 'Send OTP' }))
    })
    expect(requestPhoneOtp).toHaveBeenCalledTimes(2)
    act(() => vi.advanceTimersByTime(30_000))
    expect(screen.getByRole('button', { name: 'Resend code' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: 'Resend code' }))
    expect(requestPhoneOtp).toHaveBeenCalledTimes(3)
  })

  it('links a phone to the authenticated legacy account using phone-change verification', async () => {
    const onVerified = vi.fn()
    render(<PhoneOtpForm mode="link" onVerified={onVerified} />)

    await enterPhoneAndRequestCode()
    expect(requestPhoneOtp).toHaveBeenCalledWith('+919876543210', 'link', undefined)
    fireEvent.change(screen.getByLabelText('Digit 1 of 6'), {
      target: { value: '123456' },
    })
    await userEvent.click(screen.getByRole('button', { name: 'Verify and continue' }))

    expect(verifyPhoneOtp).toHaveBeenCalledWith(
      '+919876543210',
      '123456',
      'link',
    )
    expect(onVerified).toHaveBeenCalledOnce()
  })

  it('masks GoTrue database wrapper errors without disclosing ownership or claiming availability', async () => {
    verifyPhoneOtp.mockRejectedValueOnce(new Error('Database error updating user'))
    render(<PhoneOtpForm mode="link" onVerified={vi.fn()} />)

    await enterPhoneAndRequestCode()
    fireEvent.change(screen.getByLabelText('Digit 1 of 6'), {
      target: { value: '123456' },
    })
    await userEvent.click(screen.getByRole('button', { name: 'Verify and continue' }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('We could not verify and link this mobile number right now.')
    expect(alert.textContent?.toLowerCase()).not.toContain('database error')
    expect(alert.textContent?.toLowerCase()).not.toContain('available')
  })

  it('handles explicit duplicate-phone constraint errors safely in signup mode', async () => {
    requestPhoneOtp.mockRejectedValueOnce(
      new Error('duplicate key value violates unique constraint "uq_profiles_verified_phone_key"'),
    )
    render(
      <PhoneOtpForm
        mode="sign-up"
        fullName="Asha Rao"
        onVerified={vi.fn()}
      />,
    )

    fireEvent.change(screen.getByLabelText(/Mobile number/), {
      target: { value: '9876543210' },
    })
    await userEvent.click(screen.getByRole('button', { name: 'Send OTP' }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('This number may already belong to an account.')
    expect(alert.textContent).not.toContain('uq_profiles_verified_phone_key')
  })

  it('enforces strict Indian mobile normalization without truncating oversized or unsupported inputs', async () => {
    render(<PhoneOtpForm mode="sign-in" onVerified={vi.fn()} />)

    const phoneInput = screen.getByLabelText(/Mobile number/)
    const sendButton = screen.getByRole('button', { name: 'Send OTP' })
    expect(sendButton).toBeDisabled()

    fireEvent.change(phoneInput, { target: { value: '98765' } })
    expect(sendButton).toBeDisabled()

    for (const invalidValue of [
      '9876543210123',
      '98765432101',
      '+447911123456',
      '447911123456',
      '+09876543210',
      '5123456789',
      '05123456789',
      '+915123456789',
    ]) {
      fireEvent.change(phoneInput, { target: { value: invalidValue } })
      expect(sendButton).toBeDisabled()
      expect(screen.getByRole('alert')).toHaveTextContent(
        'Enter a valid 10-digit Indian mobile number (with optional +91 or 0 prefix) starting with 6, 7, 8, or 9.',
      )
    }

    for (const validValue of ['09876543210', '919876543210', '+91 98765 43210']) {
      fireEvent.change(phoneInput, { target: { value: validValue } })
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      expect(sendButton).toBeEnabled()
    }

    await userEvent.click(sendButton)
    expect(requestPhoneOtp).toHaveBeenCalledWith('+919876543210', 'sign-in', undefined)

    const verifyButton = screen.getByRole('button', { name: 'Verify and continue' })
    expect(verifyButton).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Digit 1 of 6'), {
      target: { value: '123' },
    })
    expect(verifyButton).toBeDisabled()
    expect(verifyPhoneOtp).not.toHaveBeenCalled()
  })

  it('respects provider wait duration on 45s rate limit and falls back safely to 30s default', async () => {
    vi.useFakeTimers()
    let resolveVerify!: () => void
    verifyPhoneOtp.mockReturnValueOnce(
      new Promise<void>((resolve) => {
        resolveVerify = resolve
      }),
    )

    render(<PhoneOtpForm mode="sign-in" onVerified={vi.fn()} />)
    await act(async () => {
      fireEvent.change(screen.getByLabelText(/Mobile number/), {
        target: { value: '9876543210' },
      })
      fireEvent.click(screen.getByRole('button', { name: 'Send OTP' }))
    })

    act(() => vi.advanceTimersByTime(30_000))
    requestPhoneOtp.mockRejectedValueOnce(
      new Error('For security purposes, you can only request this after 45 seconds.'),
    )
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Resend code' }))
    })
    expect(screen.getByRole('alert')).toHaveTextContent('Too many attempts.')
    expect(screen.getByRole('button', { name: 'Resend in 45s' })).toBeDisabled()

    act(() => vi.advanceTimersByTime(30_000))
    expect(screen.getByRole('button', { name: 'Resend in 15s' })).toBeDisabled()
    act(() => vi.advanceTimersByTime(15_000))
    expect(screen.getByRole('button', { name: 'Resend code' })).toBeEnabled()

    requestPhoneOtp.mockRejectedValueOnce(new Error('Too many requests (429)'))
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Resend code' }))
    })
    expect(screen.getByRole('button', { name: 'Resend in 30s' })).toBeDisabled()

    act(() => vi.advanceTimersByTime(30_000))
    requestPhoneOtp.mockRejectedValueOnce(new Error('Rate limit: retry after -5 seconds'))
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Resend code' }))
    })
    expect(screen.getByRole('button', { name: 'Resend in 30s' })).toBeDisabled()

    act(() => vi.advanceTimersByTime(30_000))
    requestPhoneOtp.mockRejectedValueOnce(
      new Error('Rate limit: please wait 30 minutes before trying again.'),
    )
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Resend code' }))
    })
    expect(screen.getByRole('button', { name: 'Resend in 600s' })).toBeDisabled()

    fireEvent.change(screen.getByLabelText('Digit 1 of 6'), {
      target: { value: '123456' },
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Verify and continue' }))
    })
    expect(screen.getByRole('button', { name: 'Verifying…' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Use another number' })).toBeDisabled()

    await act(async () => {
      resolveVerify()
    })
  })

  it('prepares WebOTP before sending SMS and auto-verifies exactly once on autofill', async () => {
    const callOrder: string[] = []
    let resolveCredential!: (value: { code: string } | null) => void
    let capturedSignal: AbortSignal | undefined

    ;(window as unknown as Record<string, unknown>).OTPCredential = function OTPCredential() {}
    const originalCredentials = navigator.credentials
    Object.defineProperty(navigator, 'credentials', {
      configurable: true,
      value: {
        get: vi.fn((options: { signal?: AbortSignal }) => {
          callOrder.push('webotp-start')
          capturedSignal = options.signal
          return new Promise<{ code: string } | null>((resolve) => {
            resolveCredential = resolve
          })
        }),
      },
    })

    let resolveSms!: () => void
    requestPhoneOtp.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          callOrder.push('request-otp')
          resolveSms = resolve
        }),
    )

    let resolveVerify!: () => void
    verifyPhoneOtp.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          resolveVerify = resolve
        }),
    )

    const onVerified = vi.fn()
    try {
      render(<PhoneOtpForm mode="sign-in" onVerified={onVerified} />)

      fireEvent.change(screen.getByLabelText(/Mobile number/), {
        target: { value: '9876543210' },
      })
      fireEvent.click(screen.getByRole('button', { name: 'Send OTP' }))

      expect(callOrder).toEqual(['webotp-start', 'request-otp'])
      expect(capturedSignal?.aborted).toBe(false)

      await act(async () => {
        resolveSms()
      })
      expect(screen.getByRole('group', { name: 'Six-digit verification code' })).toBeInTheDocument()

      await act(async () => {
        resolveCredential({ code: '123456' })
      })

      expect(verifyPhoneOtp).toHaveBeenCalledTimes(1)
      expect(verifyPhoneOtp).toHaveBeenCalledWith('+919876543210', '123456', 'sign-in')

      // Attempting a duplicate submit while verification is in flight does nothing.
      fireEvent.submit(screen.getByRole('button', { name: 'Verifying…' }).closest('form')!)
      expect(verifyPhoneOtp).toHaveBeenCalledTimes(1)

      await act(async () => {
        resolveVerify()
      })
      expect(onVerified).toHaveBeenCalledOnce()
      expect(capturedSignal?.aborted).toBe(true)
    } finally {
      Object.defineProperty(navigator, 'credentials', {
        configurable: true,
        value: originalCredentials,
      })
    }
  })

  it('aborts stale WebOTP listeners on number change, resend, request failure, and unmount', async () => {
    vi.useFakeTimers()
    const signals: AbortSignal[] = []
    const resolvers: Array<(value: { code: string } | null) => void> = []

    ;(window as unknown as Record<string, unknown>).OTPCredential = function OTPCredential() {}
    const originalCredentials = navigator.credentials
    Object.defineProperty(navigator, 'credentials', {
      configurable: true,
      value: {
        get: vi.fn((options: { signal: AbortSignal }) => {
          signals.push(options.signal)
          return new Promise<{ code: string } | null>((resolve) => {
            resolvers.push(resolve)
          })
        }),
      },
    })

    try {
      const { unmount } = render(<PhoneOtpForm mode="sign-in" onVerified={vi.fn()} />)

      await act(async () => {
        fireEvent.change(screen.getByLabelText(/Mobile number/), {
          target: { value: '9876543210' },
        })
        fireEvent.click(screen.getByRole('button', { name: 'Send OTP' }))
      })
      expect(signals).toHaveLength(1)
      expect(signals[0].aborted).toBe(false)

      // Resending aborts the old listener and prepares a fresh listener.
      act(() => vi.advanceTimersByTime(30_000))
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: 'Resend code' }))
      })
      expect(signals).toHaveLength(2)
      expect(signals[0].aborted).toBe(true)
      expect(signals[1].aborted).toBe(false)

      // Late resolution of the stale listener does not verify.
      await act(async () => {
        resolvers[0]({ code: '999999' })
      })
      expect(verifyPhoneOtp).not.toHaveBeenCalled()

      // Changing phone number aborts the current listener.
      fireEvent.click(screen.getByRole('button', { name: 'Use another number' }))
      expect(signals[1].aborted).toBe(true)

      // Request failure aborts the newly prepared listener.
      requestPhoneOtp.mockRejectedValueOnce(new Error('Network error'))
      await act(async () => {
        fireEvent.change(screen.getByLabelText(/Mobile number/), {
          target: { value: '9123456789' },
        })
        fireEvent.click(screen.getByRole('button', { name: 'Send OTP' }))
      })
      expect(signals).toHaveLength(3)
      expect(signals[2].aborted).toBe(true)

      // Successful send followed by unmount aborts on cleanup.
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: 'Send OTP' }))
      })
      expect(signals).toHaveLength(4)
      expect(signals[3].aborted).toBe(false)
      unmount()
      expect(signals[3].aborted).toBe(true)
    } finally {
      Object.defineProperty(navigator, 'credentials', {
        configurable: true,
        value: originalCredentials,
      })
    }
  })
})
