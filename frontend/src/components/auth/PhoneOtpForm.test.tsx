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
    signIn: vi.fn(),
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
  })

  it('creates a phone account and accepts a pasted six-digit OTP', async () => {
    const onVerified = vi.fn()
    render(
      <PhoneOtpForm
        mode="sign-up"
        fullName="Asha Rao"
        email="asha@example.test"
        onVerified={onVerified}
      />,
    )

    await enterPhoneAndRequestCode()
    expect(requestPhoneOtp).toHaveBeenCalledWith(
      '+919876543210',
      'sign-up',
      { fullName: 'Asha Rao', email: 'asha@example.test' },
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
})
