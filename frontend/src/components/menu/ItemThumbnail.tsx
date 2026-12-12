import { useState } from 'react'
import {
  Coffee,
  Cookie,
  CupSoda,
  Sparkles,
  Store,
  UtensilsCrossed,
} from 'lucide-react'

type ItemThumbnailProps = {
  imageUrl?: string | null
  categoryName?: string | null
  itemName?: string | null
  sizeClass?: string
}

type CategoryIconKind = 'beverage' | 'hot' | 'snack' | 'essential' | 'shop' | 'food'

function selectCategoryIconKind(
  categoryName?: string | null,
  itemName?: string | null,
): CategoryIconKind {
  const haystack = `${categoryName ?? ''} ${itemName ?? ''}`.toLowerCase()
  if (
    haystack.includes('beverage') ||
    haystack.includes('drink') ||
    haystack.includes('cola') ||
    haystack.includes('coke') ||
    haystack.includes('sprite') ||
    haystack.includes('fanta') ||
    haystack.includes('dew') ||
    haystack.includes('thums') ||
    haystack.includes('campa') ||
    haystack.includes('sting') ||
    haystack.includes('milk')
  ) {
    return 'beverage'
  }
  if (
    haystack.includes('chai') ||
    haystack.includes('coffee') ||
    haystack.includes('maggi') ||
    haystack.includes('hot snack')
  ) {
    return 'hot'
  }
  if (
    haystack.includes('chip') ||
    haystack.includes('namkeen') ||
    haystack.includes('biscuit') ||
    haystack.includes('chocolate') ||
    haystack.includes('kurkure') ||
    haystack.includes('lay') ||
    haystack.includes('dairy milk')
  ) {
    return 'snack'
  }
  if (
    haystack.includes('soap') ||
    haystack.includes('essential') ||
    haystack.includes('dettol') ||
    haystack.includes('dove') ||
    haystack.includes('pears') ||
    haystack.includes('lifebuoy')
  ) {
    return 'essential'
  }
  if (haystack.includes('other') || haystack.includes('shop')) {
    return 'shop'
  }
  return 'food'
}

function renderCategoryIcon(kind: CategoryIconKind) {
  switch (kind) {
    case 'beverage':
      return <CupSoda size={22} />
    case 'hot':
      return <Coffee size={22} />
    case 'snack':
      return <Cookie size={22} />
    case 'essential':
      return <Sparkles size={22} />
    case 'shop':
      return <Store size={22} />
    case 'food':
      return <UtensilsCrossed size={22} />
  }
}

export function ItemThumbnail({
  imageUrl,
  categoryName,
  itemName,
  sizeClass = 'h-16 w-16',
}: ItemThumbnailProps) {
  const [failed, setFailed] = useState(false)
  const iconKind = selectCategoryIconKind(categoryName, itemName)

  if (imageUrl && !failed) {
    return (
      <div
        className={`${sizeClass} relative shrink-0 overflow-hidden rounded-xl border border-line bg-paper`}
      >
        <img
          src={imageUrl}
          alt=""
          width={64}
          height={64}
          loading="lazy"
          decoding="async"
          onError={() => setFailed(true)}
          className="h-full w-full object-cover"
        />
      </div>
    )
  }

  return (
    <span
      aria-hidden="true"
      className={`${sizeClass} flex shrink-0 items-center justify-center rounded-xl border border-line bg-paper text-chili`}
    >
      {renderCategoryIcon(iconKind)}
    </span>
  )
}
