import type { VendorType } from '@/types'

export type VendorTypeOption = {
  value: VendorType
  label: string
  shortLabel: string
  tagline: string
  description: string
}

export const VENDOR_TYPE_OPTIONS: readonly VendorTypeOption[] = [
  {
    value: 'shop',
    label: 'Campus Shop',
    shortLabel: 'Campus Shop',
    tagline: 'Snacks, packaged items, chai/Maggi & daily essentials',
    description:
      'Auto-preloads Beverages, Maggi & Chai, Chips, Biscuits, Soaps, and Other categories.',
  },
  {
    value: 'restaurant',
    label: 'Restaurant / Cafe',
    shortLabel: 'Restaurant',
    tagline: 'Full meals, starters, rice & beverages',
    description:
      'Auto-creates Starters, Main Course, Breads & Rice, Combos, pre-seeded Beverages, and Other.',
  },
  {
    value: 'street_food',
    label: 'Street Food Stall / Tapri',
    shortLabel: 'Street Food',
    tagline: 'Chaat, momos, rolls & fast street snacks',
    description:
      'Auto-creates Chaat & Snacks, Momos & Rolls, Fast Food, and Other categories for your own menu.',
  },
]

export const VENDOR_TYPE_LABELS: Record<VendorType, string> = {
  shop: 'Campus Shop',
  restaurant: 'Restaurant',
  street_food: 'Street Food',
}

export function getVendorTypeLabel(vendorType?: VendorType | null): string {
  if (!vendorType) {
    return VENDOR_TYPE_LABELS.restaurant
  }
  return VENDOR_TYPE_LABELS[vendorType] ?? VENDOR_TYPE_LABELS.restaurant
}
