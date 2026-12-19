import { useState } from 'react'
import {
  Coffee,
  Cookie,
  CupSoda,
  Flame,
  Soup,
  Sparkles,
  Store,
  UtensilsCrossed,
} from 'lucide-react'
import { cn } from '@/lib/cn'
import {
  matchDefaultMenuImage,
  matchFallbackSvgImage,
} from '@/lib/default-menu-images'

type ItemThumbnailProps = {
  imageUrl?: string | null
  categoryName?: string | null
  itemName?: string | null
  sizeClass?: string
}

type CategoryVisualKind =
  | 'beverage'
  | 'chai_coffee'
  | 'maggi_instant'
  | 'biscuits_snacks'
  | 'street_food'
  | 'soaps_care'
  | 'shop_other'
  | 'restaurant_food'

function matchVisualKindText(text: string): CategoryVisualKind | null {
  if (!text) return null
  if (
    text.includes('chai') ||
    text.includes('tea') ||
    text.includes('coffee')
  ) {
    return 'chai_coffee'
  }
  if (
    text.includes('maggi') ||
    text.includes('noodle') ||
    text.includes('instant') ||
    text.includes('pattie') ||
    text.includes('pasta')
  ) {
    return 'maggi_instant'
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
    text.includes('soda')
  ) {
    return 'beverage'
  }
  if (
    text.includes('soap') ||
    text.includes('essential') ||
    text.includes('personal') ||
    text.includes('dettol') ||
    text.includes('dove') ||
    text.includes('pears') ||
    text.includes('lifebuoy')
  ) {
    return 'soaps_care'
  }
  if (
    text.includes('chaat') ||
    text.includes('momo') ||
    text.includes('roll') ||
    text.includes('street') ||
    text.includes('samosa') ||
    text.includes('tikki') ||
    text.includes('fast food')
  ) {
    return 'street_food'
  }
  if (
    text.includes('chip') ||
    text.includes('namkeen') ||
    text.includes('biscuit') ||
    text.includes('chocolate') ||
    text.includes('snack') ||
    text.includes('kurkure') ||
    text.includes('lay') ||
    text.includes('bhujia') ||
    text.includes('peanut') ||
    text.includes('good day') ||
    text.includes('happy') ||
    text.includes('digestive') ||
    text.includes('dairy milk') ||
    text.includes('munch') ||
    text.includes('perk')
  ) {
    return 'biscuits_snacks'
  }
  if (text.includes('other') || text.includes('shop')) {
    return 'shop_other'
  }
  return null
}

function selectCategoryVisualKind(
  categoryName?: string | null,
  itemName?: string | null,
): CategoryVisualKind {
  return (
    matchVisualKindText((itemName ?? '').toLowerCase()) ??
    matchVisualKindText((categoryName ?? '').toLowerCase()) ??
    'restaurant_food'
  )
}

const FALLBACK_STYLES: Record<CategoryVisualKind, string> = {
  beverage: 'bg-sky-50 text-sky-700',
  chai_coffee: 'bg-amber-50 text-amber-800',
  maggi_instant: 'bg-orange-50 text-chili',
  biscuits_snacks: 'bg-yellow-50 text-amber-800',
  street_food: 'bg-red-50 text-chili',
  soaps_care: 'bg-sage/10 text-sage',
  shop_other: 'bg-paper text-ink',
  restaurant_food: 'bg-paper text-chili',
}

function renderCategoryIcon(kind: CategoryVisualKind) {
  switch (kind) {
    case 'beverage':
      return <CupSoda size={24} />
    case 'chai_coffee':
      return <Coffee size={24} />
    case 'maggi_instant':
      return <Soup size={24} />
    case 'biscuits_snacks':
      return <Cookie size={24} />
    case 'street_food':
      return <Flame size={24} />
    case 'soaps_care':
      return <Sparkles size={24} />
    case 'shop_other':
      return <Store size={24} />
    case 'restaurant_food':
      return <UtensilsCrossed size={24} />
  }
}

export function ItemThumbnail({
  imageUrl,
  categoryName,
  itemName,
  sizeClass = 'h-20 w-20',
}: ItemThumbnailProps) {
  const defaultPhotoSrc = matchDefaultMenuImage(itemName, categoryName)
  const fallbackSvgSrc = matchFallbackSvgImage(itemName, categoryName)
  const trimmedCustomUrl = imageUrl?.trim() || null
  const scopeKey = `${trimmedCustomUrl ?? ''}|${defaultPhotoSrc}|${fallbackSvgSrc}`
  const [imageState, setImageState] = useState<{
    scopeKey: string
    failedSrcs: string[]
    loadedSrc: string | null
  }>({
    scopeKey,
    failedSrcs: [],
    loadedSrc: null,
  })

  const failedSrcs = imageState.scopeKey === scopeKey ? imageState.failedSrcs : []
  const loadedSrc = imageState.scopeKey === scopeKey ? imageState.loadedSrc : null

  const visualKind = selectCategoryVisualKind(categoryName, itemName)
  const candidateSrcs = Array.from(
    new Set(
      [trimmedCustomUrl, defaultPhotoSrc, fallbackSvgSrc].filter(
        (value): value is string => Boolean(value),
      ),
    ),
  )
  const activeSrc = candidateSrcs.find((src) => !failedSrcs.includes(src)) ?? null
  const isLoaded =
    activeSrc !== null &&
    (loadedSrc === activeSrc || activeSrc.endsWith('.svg'))

  if (activeSrc) {
    return (
      <div
        className={cn(
          sizeClass,
          'relative aspect-square shrink-0 overflow-hidden rounded-xl border border-line bg-paper',
        )}
      >
        {!isLoaded ? (
          <span
            aria-hidden="true"
            className="absolute inset-0 animate-pulse bg-ink/10 motion-reduce:animate-none"
          />
        ) : null}
        <img
          src={activeSrc}
          alt=""
          width={80}
          height={80}
          loading="lazy"
          decoding="async"
          onLoad={() =>
            setImageState((prev) => ({
              scopeKey,
              failedSrcs: prev.scopeKey === scopeKey ? prev.failedSrcs : [],
              loadedSrc: activeSrc,
            }))
          }
          onError={() =>
            setImageState((prev) => {
              const currentFailed = prev.scopeKey === scopeKey ? prev.failedSrcs : []
              return {
                scopeKey,
                failedSrcs: currentFailed.includes(activeSrc)
                  ? currentFailed
                  : [...currentFailed, activeSrc],
                loadedSrc: prev.scopeKey === scopeKey ? prev.loadedSrc : null,
              }
            })
          }
          className={cn(
            'aspect-square h-full w-full object-cover transition-opacity duration-150',
            isLoaded ? 'opacity-100' : 'opacity-0',
          )}
        />
      </div>
    )
  }

  return (
    <span
      aria-hidden="true"
      className={cn(
        sizeClass,
        FALLBACK_STYLES[visualKind],
        'flex aspect-square shrink-0 items-center justify-center rounded-xl border border-line',
      )}
    >
      {renderCategoryIcon(visualKind)}
    </span>
  )
}
