const MONEY_PATTERN = /^\d+(?:\.\d{1,2})?$/

export function amountToPaise(amount: string | number): bigint {
  const normalized = typeof amount === 'number' ? amount.toFixed(2) : amount
  if (!MONEY_PATTERN.test(normalized)) {
    throw new Error('The server returned an invalid monetary amount.')
  }
  const [rupees, paise = ''] = normalized.split('.')
  return BigInt(rupees) * 100n + BigInt(paise.padEnd(2, '0'))
}

export function formatPaise(paise: bigint): string {
  const rupees = new Intl.NumberFormat('en-IN', {
    maximumFractionDigits: 0,
  }).format(paise / 100n)
  return `₹${rupees}.${(paise % 100n).toString().padStart(2, '0')}`
}

export function formatRupees(amount: string | number): string {
  return formatPaise(amountToPaise(amount))
}
