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
    label: 'Shop',
    shortLabel: 'Shop',
    tagline: 'Snacks, packaged items, chai/Maggi, fruits & daily essentials',
    description:
      'Auto-preloads Beverages, Maggi & Chai, Chips, Biscuits, Daily Essentials, Fruits & Fresh, and Other (start Out of Stock until activated).',
  },
  {
    value: 'restaurant',
    label: 'Restaurant & Cafe',
    shortLabel: 'Restaurant',
    tagline: 'Coffee, starters, pizzas, main course, breads, rice & combos',
    description:
      'Auto-creates Cafe & Coffee, Starters, Main Course, Breads & Rice, Combos, Beverages, and Other (start Out of Stock until activated).',
  },
  {
    value: 'street_food',
    label: 'Street Food Stall / Tapri',
    shortLabel: 'Street Food',
    tagline: 'Chaat, momos, rolls & fast street snacks',
    description:
      'Auto-populates Momos & Rolls, Chaat & Snacks, Fast Food, and Other categories (start Out of Stock until activated).',
  },
]

export const VENDOR_TYPE_LABELS: Record<VendorType, string> = {
  shop: 'Shop',
  restaurant: 'Restaurant',
  street_food: 'Street Food',
}

export function getVendorTypeLabel(vendorType?: VendorType | null): string {
  if (!vendorType) {
    return VENDOR_TYPE_LABELS.restaurant
  }
  return VENDOR_TYPE_LABELS[vendorType] ?? VENDOR_TYPE_LABELS.restaurant
}
