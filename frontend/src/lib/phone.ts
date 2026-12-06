const INDIAN_MOBILE_PATTERN = /^[6-9][0-9]{9}$/
const ALLOWED_PHONE_CHARS = /^\+?[0-9(][0-9().\s-]*$/

/**
 * Validate and normalize an Indian mobile number to E.164 (`+91XXXXXXXXXX`).
 * Accepts 10-digit national numbers starting with 6-9, `0`-prefixed 11-digit numbers,
 * or `91` / `+91`-prefixed numbers with spaces, dashes, or parentheses.
 */
export function normalizeIndianMobile(value: string): string | null {
  const trimmed = value.trim()
  if (!trimmed || !ALLOWED_PHONE_CHARS.test(trimmed)) {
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

  return national && INDIAN_MOBILE_PATTERN.test(national) ? `+91${national}` : null
}

/**
 * Convert stored E.164 `+91XXXXXXXXXX` or legacy phone string to editable 10-digit
 * Indian mobile form input when possible.
 */
export function toEditableIndianMobile(value: string | null | undefined): string {
  if (!value) {
    return ''
  }
  const normalized = normalizeIndianMobile(value)
  if (normalized && normalized.startsWith('+91')) {
    return normalized.slice(3)
  }
  return value.trim()
}
