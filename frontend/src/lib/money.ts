const MONEY_PATTERN = /^-?\d+(?:\.\d{1,2})?$/

export function amountToPaise(amount: string | number): bigint {
  const normalized = typeof amount === 'number' ? amount.toFixed(2) : amount
  if (!MONEY_PATTERN.test(normalized)) {
    throw new Error('The server returned an invalid monetary amount.')
  }
  const isNegative = normalized.startsWith('-')
  const unsigned = isNegative ? normalized.slice(1) : normalized
  const [rupees, paise = ''] = unsigned.split('.')
  const value = BigInt(rupees) * 100n + BigInt(paise.padEnd(2, '0'))
  return isNegative ? -value : value
}

export function formatPaise(paise: bigint): string {
  const isNegative = paise < 0n
  const abs = isNegative ? -paise : paise
  const rupees = new Intl.NumberFormat('en-IN', {
    maximumFractionDigits: 0,
  }).format(abs / 100n)
  const formatted = `₹${rupees}.${(abs % 100n).toString().padStart(2, '0')}`
  return isNegative ? `-${formatted}` : formatted
}

export function formatRupees(amount: string | number): string {
  return formatPaise(amountToPaise(amount))
}
