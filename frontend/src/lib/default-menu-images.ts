export const DEFAULT_GENERIC_MENU_IMAGE = '/images/defaults/fallback-dish.svg'

export const MAX_MENU_IMAGE_UPLOAD_BYTES = 2 * 1024 * 1024

export const ALLOWED_MENU_IMAGE_MIME_TYPES = [
  'image/jpeg',
  'image/png',
  'image/webp',
] as const

export type AllowedMenuImageMimeType = (typeof ALLOWED_MENU_IMAGE_MIME_TYPES)[number]

export function matchDefaultMenuImage(
  itemName?: string | null,
  categoryName?: string | null,
): string {
  const candidates = [itemName ?? '', categoryName ?? '']
  for (const raw of candidates) {
    const text = raw.toLowerCase()
    if (!text) continue
    if (text.includes('chai') || text.includes('tea') || text.includes('coffee') || text.includes('latte') || text.includes('espresso')) {
      return '/images/defaults/chai-coffee.svg'
    }
    if (text.includes('maggi') || text.includes('noodle') || text.includes('instant') || text.includes('pattie') || text.includes('pasta') || text.includes('ramen')) {
      return '/images/defaults/maggi-noodles.svg'
    }
    if (
      text.includes('beverage') ||
      text.includes('drink') ||
      /\bcola\b/.test(text) ||
      text.includes('coke') ||
      text.includes('sprite') ||
      text.includes('fanta') ||
      text.includes('dew') ||
      text.includes('thums') ||
      text.includes('campa') ||
      text.includes('sting') ||
      text.includes('milk') ||
      text.includes('juice') ||
      text.includes('soda') ||
      text.includes('lassi') ||
      text.includes('shake')
    ) {
      return '/images/defaults/beverages.svg'
    }
    if (
      text.includes('soap') ||
      text.includes('essential') ||
      text.includes('personal') ||
      text.includes('dettol') ||
      text.includes('dove') ||
      text.includes('pears') ||
      text.includes('lifebuoy') ||
      text.includes('toothpaste') ||
      text.includes('brush') ||
      text.includes('sanitary')
    ) {
      return '/images/defaults/essentials.svg'
    }
    if (
      text.includes('biscuit') ||
      text.includes('chocolate') ||
      text.includes('cookie') ||
      text.includes('good day') ||
      text.includes('happy') ||
      text.includes('digestive') ||
      text.includes('dairy milk') ||
      text.includes('munch') ||
      text.includes('perk') ||
      text.includes('cake') ||
      text.includes('brownie')
    ) {
      return '/images/defaults/biscuits-chocolates.svg'
    }
    if (
      text.includes('chip') ||
      text.includes('namkeen') ||
      text.includes('kurkure') ||
      text.includes('lay') ||
      text.includes('bhujia') ||
      text.includes('peanut') ||
      text.includes('popcorn') ||
      text.includes('wafer')
    ) {
      return '/images/defaults/chips-snacks.svg'
    }
    if (
      text.includes('chaat') ||
      text.includes('momo') ||
      text.includes('roll') ||
      text.includes('street') ||
      text.includes('samosa') ||
      text.includes('tikki') ||
      text.includes('vada') ||
      text.includes('pav') ||
      text.includes('pakora') ||
      text.includes('fast food') ||
      text.includes('burger') ||
      text.includes('sandwich') ||
      text.includes('fries')
    ) {
      return '/images/defaults/street-food.svg'
    }
    if (
      text.includes('thali') ||
      text.includes('biryani') ||
      text.includes('rice') ||
      text.includes('pulao') ||
      text.includes('khichdi') ||
      text.includes('bowl') ||
      text.includes('combo') ||
      text.includes('meal')
    ) {
      return '/images/defaults/rice-thali.svg'
    }
    if (
      text.includes('paneer') ||
      text.includes('curry') ||
      text.includes('dal') ||
      text.includes('roti') ||
      text.includes('naan') ||
      text.includes('paratha') ||
      text.includes('bread') ||
      text.includes('main course') ||
      text.includes('starter') ||
      text.includes('masala') ||
      text.includes('kulcha')
    ) {
      return '/images/defaults/breads-curry.svg'
    }
  }
  return DEFAULT_GENERIC_MENU_IMAGE
}
