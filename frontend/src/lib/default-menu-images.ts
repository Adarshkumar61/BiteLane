export const DEFAULT_GENERIC_MENU_IMAGE = '/images/defaults/fallback-dish.svg'

export const MAX_MENU_IMAGE_UPLOAD_BYTES = 2 * 1024 * 1024

export const ALLOWED_MENU_IMAGE_MIME_TYPES = [
  'image/jpeg',
  'image/png',
  'image/webp',
] as const

export type AllowedMenuImageMimeType = (typeof ALLOWED_MENU_IMAGE_MIME_TYPES)[number]

export function isBundledDefaultMenuImage(url?: string | null): boolean {
  const trimmed = url?.trim() ?? ''
  return trimmed.startsWith('/catalog/') || trimmed.startsWith('/images/defaults/')
}

export function matchFallbackSvgImage(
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
    if (text.includes('maggi') || text.includes('noodle') || text.includes('chowmein') || text.includes('instant') || text.includes('pattie') || text.includes('pasta')) {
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
      text.includes('shampoo') ||
      text.includes('surf') ||
      text.includes('essential') ||
      text.includes('dettol') ||
      text.includes('dove') ||
      text.includes('pears') ||
      text.includes('lifebuoy')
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
      text.includes('perk')
    ) {
      return '/images/defaults/biscuits-chocolates.svg'
    }
    if (
      text.includes('chip') ||
      text.includes('namkeen') ||
      text.includes('chana') ||
      text.includes('taka tak') ||
      text.includes('puffcorn') ||
      text.includes('kurkure') ||
      text.includes('lay') ||
      text.includes('bhujia') ||
      text.includes('peanut')
    ) {
      return '/images/defaults/chips-snacks.svg'
    }
    if (
      text.includes('chaat') ||
      text.includes('momo') ||
      text.includes('roll') ||
      text.includes('pani puri') ||
      text.includes('tikki') ||
      text.includes('street') ||
      text.includes('fast food') ||
      text.includes('pizza') ||
      text.includes('sandwich') ||
      text.includes('fries') ||
      text.includes('chilli')
    ) {
      return '/images/defaults/street-food.svg'
    }
    if (
      text.includes('thali') ||
      text.includes('rice') ||
      text.includes('chawal') ||
      text.includes('combo') ||
      text.includes('bowl')
    ) {
      return '/images/defaults/rice-thali.svg'
    }
    if (
      text.includes('paneer') ||
      text.includes('curry') ||
      text.includes('dal') ||
      text.includes('chole') ||
      text.includes('roti') ||
      text.includes('naan') ||
      text.includes('bread') ||
      text.includes('main course') ||
      text.includes('starter')
    ) {
      return '/images/defaults/breads-curry.svg'
    }
  }
  return DEFAULT_GENERIC_MENU_IMAGE
}

export function matchDefaultMenuImage(
  itemName?: string | null,
  categoryName?: string | null,
): string {
  const candidates = [itemName ?? '', categoryName ?? '']
  for (const raw of candidates) {
    const text = raw.toLowerCase()
    if (!text) continue
    if (text.includes('cold coffee') && text.includes('ice cream')) return '/catalog/cold-coffee-icecream.webp'
    if (text.includes('cold coffee')) return '/catalog/cold-coffee.webp'
    if (text.includes('cappuccino') || text.includes('latte') || text.includes('cafe coffee')) return '/catalog/cappuccino-latte.webp'
    if (text.includes('sachet') && text.includes('coffee')) return '/catalog/coffee-sachet-2.webp'
    if (text.includes('chai') || text.includes('tea')) return '/catalog/masala-chai.webp'
    if (text.includes('coffee') || text.includes('espresso')) return '/catalog/hot-coffee.webp'
    if (text.includes('chocolate') && text.includes('shake')) return '/catalog/chocolate-shake.webp'
    if (text.includes('sandwich')) return '/catalog/veg-grilled-sandwich.webp'
    if (text.includes('paneer') && text.includes('pizza')) return '/catalog/paneer-tikka-pizza.webp'
    if (text.includes('capsicum') && text.includes('pizza')) return '/catalog/capsicum-pizza.webp'
    if (text.includes('corn') && text.includes('pizza')) return '/catalog/corn-pizza.webp'
    if (text.includes('pizza')) return '/catalog/margherita-pizza.webp'
    if (text.includes('chilli potato')) return '/catalog/chilli-potato.webp'
    if (text.includes('paneer chilli')) return '/catalog/paneer-chilli.webp'
    if (text.includes('fries')) return '/catalog/french-fries.webp'
    if (text.includes('paneer') && text.includes('naan')) return '/catalog/paneer-naan-combo.webp'
    if (text.includes('kadhai') && text.includes('paneer')) return '/catalog/kadhai-paneer.webp'
    if (text.includes('paneer') && (text.includes('butter') || text.includes('masala') || text.includes('curry'))) return '/catalog/paneer-butter-masala.webp'
    if (text.includes('dal')) return '/catalog/dal-tadka.webp'
    if (text.includes('chole') && (text.includes('chawal') || text.includes('rice'))) return '/catalog/chole-chawal.webp'
    if (text.includes('rajma')) return '/catalog/rajma-chawal.webp'
    if (text.includes('chole')) return '/catalog/chole-masala.webp'
    if (text.includes('roti')) return '/catalog/tandoori-roti.webp'
    if (text.includes('naan') || text.includes('bread')) return '/catalog/butter-naan.webp'
    if (text.includes('fried rice')) return '/catalog/veg-fried-rice.webp'
    if (text.includes('rice')) return '/catalog/jeera-rice.webp'
    if (text.includes('kurkure') && text.includes('momo')) return '/catalog/kurkure-momos.webp'
    if (text.includes('fried') && text.includes('momo')) return '/catalog/fried-momos.webp'
    if (text.includes('momo')) return '/catalog/steamed-momos.webp'
    if (text.includes('roll')) return '/catalog/veg-kathi-roll.webp'
    if (text.includes('pani puri') || text.includes('golgappa')) return '/catalog/pani-puri.webp'
    if (text.includes('tikki') || text.includes('chaat')) return '/catalog/aloo-tikki-chaat.webp'
    if (text.includes('paneer') && text.includes('chowmein')) return '/catalog/paneer-chowmein.webp'
    if (text.includes('chowmein') || text.includes('hakka')) return '/catalog/veg-chowmein.webp'
    if (text.includes('maggi') || text.includes('noodle') || text.includes('instant')) return '/catalog/masala-maggi.webp'
    if (text.includes('pattie') || text.includes('puff')) return '/catalog/veg-patties.webp'
    if (text.includes('banana') || text.includes('kela') || text.includes('fruit')) return '/catalog/banana-1kg.webp'
    if (text.includes('milk') && (text.includes('small') || text.includes('10'))) return '/catalog/milk-10.webp'
    if (text.includes('milk')) return '/catalog/milk-38.webp'
    if (text.includes('diet')) return '/catalog/diet-coke.webp'
    if (text.includes('energy') || text.includes('sting')) return '/catalog/energy-drink.webp'
    if (text.includes('sprite') || text.includes('mountain dew') || text.includes('fanta')) return '/catalog/lemon-soda.webp'
    if (text.includes('coca') || /\bcola\b/.test(text) || text.includes('thums') || text.includes('beverage') || text.includes('drink')) return '/catalog/cola-bottle.webp'
    if (text.includes('chana')) return '/catalog/roasted-chana.webp'
    if (text.includes('cream') && text.includes('onion')) return '/catalog/lays-cream-onion.webp'
    if (text.includes('magic masala')) return '/catalog/lays-magic-masala.webp'
    if (text.includes('puffcorn')) return '/catalog/kurkure-puffcorn.webp'
    if (text.includes('taka tak') && text.includes('5')) return '/catalog/taka-tak-5.webp'
    if (text.includes('taka tak')) return '/catalog/taka-tak-10.webp'
    if (text.includes('chip') || text.includes('namkeen') || text.includes('kurkure') || text.includes('bhujia') || text.includes('peanut')) return '/catalog/classic-chips.webp'
    if (text.includes('biscuit') || text.includes('cookie')) return '/catalog/biscuit-pack.webp'
    if (text.includes('chocolate') || text.includes('dairy milk') || text.includes('munch') || text.includes('perk')) return '/catalog/chocolate-bar.webp'
    if (text.includes('dove') && text.includes('shampoo')) return '/catalog/dove-shampoo-5.webp'
    if (text.includes('shampoo')) return '/catalog/shampoo-sachet-5.webp'
    if (text.includes('surf') || text.includes('detergent')) return '/catalog/surf-excel-10.webp'
    if (text.includes('soap') || text.includes('essential')) return '/catalog/bath-soap.webp'
  }
  return matchFallbackSvgImage(itemName, categoryName)
}
