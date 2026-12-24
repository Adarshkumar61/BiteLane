import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { OrderLocationType } from '@/types'

export const MAX_ITEM_QUANTITY = 20
export const CAMPUS_FIXED_PICKUP_LOCATION = 'Main Gate'

export type CartLine = {
  menuItemId: string
  quantity: number
}

export type CheckoutProgress = {
  ownerId: string | null
  orderLocationType: OrderLocationType | null
  customerLocation: string
  specialInstructions: string
  orderIdempotencyKey: string | null
  orderId: string | null
  orderNumber: string | null
  paymentIdempotencyKey: string | null
  paymentId: string | null
}

export type PreviousOrderReference = {
  ownerId: string | null
  orderId: string
  orderNumber: string | null
  paymentId: string | null
}

type CartData = {
  restaurantSlug: string | null
  items: CartLine[]
  checkout: CheckoutProgress
  previousOrder: PreviousOrderReference | null
}

type AddItemResult =
  | 'added'
  | 'different-restaurant'
  | 'quantity-limit'
  | 'invalid-input'

export function isValidCartQuantity(value: unknown): value is number {
  return (
    typeof value === 'number' &&
    Number.isFinite(value) &&
    Number.isInteger(value) &&
    value >= 1 &&
    value <= MAX_ITEM_QUANTITY
  )
}

export function buildCartCheckoutFingerprint(params: {
  restaurantSlug: string | null
  items: ReadonlyArray<CartLine>
  orderLocationType: OrderLocationType | null
  customerLocation: string
  specialInstructions: string
}): string {
  const normalizedItems = [...params.items]
    .sort((a, b) => a.menuItemId.localeCompare(b.menuItemId))
    .map((item) => `${item.menuItemId}:${item.quantity}`)
  return JSON.stringify({
    restaurantSlug: params.restaurantSlug ?? '',
    items: normalizedItems,
    orderLocationType: params.orderLocationType ?? '',
    customerLocation:
      params.orderLocationType === 'campus'
        ? CAMPUS_FIXED_PICKUP_LOCATION
        : params.customerLocation.trim(),
    specialInstructions: params.specialInstructions.trim(),
  })
}

type CartStore = CartData & {
  addItem: (restaurantSlug: string, menuItemId: string) => AddItemResult
  replaceCartWithItem: (restaurantSlug: string, menuItemId: string) => void
  decrementItem: (menuItemId: string) => void
  setQuantity: (menuItemId: string, quantity: number) => void
  removeItem: (menuItemId: string) => void
  clearCart: () => void
  clearPurchasedCart: () => void
  clearPreviousOrder: () => void
  setCheckoutProgress: (progress: Partial<CheckoutProgress>) => void
  setCheckoutOwner: (ownerId: string) => void
  detachOrderForModification: (previous?: PreviousOrderReference | null) => void
  resetCheckout: () => void
}

type PersistedCart = Pick<CartData, 'restaurantSlug' | 'items' | 'checkout' | 'previousOrder'>

function emptyCheckoutProgress(): CheckoutProgress {
  return {
    ownerId: null,
    orderLocationType: null,
    customerLocation: '',
    specialInstructions: '',
    orderIdempotencyKey: null,
    orderId: null,
    orderNumber: null,
    paymentIdempotencyKey: null,
    paymentId: null,
  }
}

function detachBoundOrder(
  checkout: CheckoutProgress,
  existingPreviousOrder: PreviousOrderReference | null,
): {
  nextCheckout: CheckoutProgress
  nextPreviousOrder: PreviousOrderReference | null
} {
  const nextPreviousOrder = checkout.orderId
    ? {
        ownerId: checkout.ownerId,
        orderId: checkout.orderId,
        orderNumber: checkout.orderNumber,
        paymentId: checkout.paymentId,
      }
    : existingPreviousOrder
  return {
    nextCheckout: {
      ...checkout,
      orderIdempotencyKey: null,
      orderId: null,
      orderNumber: null,
      paymentIdempotencyKey: null,
      paymentId: null,
    },
    nextPreviousOrder,
  }
}

function sanitizePersistedCart(persistedState: unknown): PersistedCart {
  const previous =
    typeof persistedState === 'object' && persistedState !== null
      ? (persistedState as Partial<PersistedCart> & {
          checkout?: Partial<CheckoutProgress>
          previousOrder?: Partial<PreviousOrderReference> | null
        })
      : {}

  const cleanRestaurantSlug =
    typeof previous.restaurantSlug === 'string' && previous.restaurantSlug.trim().length > 0
      ? previous.restaurantSlug.trim()
      : null

  const seenIds = new Set<string>()
  const cleanItems: CartLine[] = []
  if (cleanRestaurantSlug && Array.isArray(previous.items)) {
    for (const entry of previous.items) {
      if (typeof entry !== 'object' || entry === null) {
        continue
      }
      const record = entry as Record<string, unknown>
      const menuItemId =
        typeof record.menuItemId === 'string' ? record.menuItemId.trim() : ''
      if (!menuItemId || seenIds.has(menuItemId)) {
        continue
      }
      if (!isValidCartQuantity(record.quantity)) {
        continue
      }
      seenIds.add(menuItemId)
      cleanItems.push({ menuItemId, quantity: record.quantity })
    }
  }

  const prevCheckout =
    typeof previous.checkout === 'object' && previous.checkout !== null
      ? previous.checkout
      : undefined
  const orderLocationType =
    prevCheckout?.orderLocationType === 'campus' ||
    prevCheckout?.orderLocationType === 'outside'
      ? prevCheckout.orderLocationType
      : null

  const prevOrder =
    typeof previous.previousOrder === 'object' &&
    previous.previousOrder !== null &&
    typeof previous.previousOrder.orderId === 'string' &&
    previous.previousOrder.orderId.trim().length > 0
      ? {
          ownerId:
            typeof previous.previousOrder.ownerId === 'string'
              ? previous.previousOrder.ownerId
              : null,
          orderId: previous.previousOrder.orderId,
          orderNumber:
            typeof previous.previousOrder.orderNumber === 'string'
              ? previous.previousOrder.orderNumber
              : null,
          paymentId:
            typeof previous.previousOrder.paymentId === 'string'
              ? previous.previousOrder.paymentId
              : null,
        }
      : null

  const empty = emptyCheckoutProgress()
  return {
    restaurantSlug: cleanItems.length > 0 ? cleanRestaurantSlug : null,
    items: cleanItems,
    checkout: {
      ...empty,
      ownerId: typeof prevCheckout?.ownerId === 'string' ? prevCheckout.ownerId : null,
      orderLocationType,
      customerLocation:
        orderLocationType === 'campus'
          ? CAMPUS_FIXED_PICKUP_LOCATION
          : typeof prevCheckout?.customerLocation === 'string'
            ? prevCheckout.customerLocation
            : '',
      specialInstructions:
        typeof prevCheckout?.specialInstructions === 'string'
          ? prevCheckout.specialInstructions
          : '',
      orderIdempotencyKey:
        typeof prevCheckout?.orderIdempotencyKey === 'string'
          ? prevCheckout.orderIdempotencyKey
          : null,
      orderId: typeof prevCheckout?.orderId === 'string' ? prevCheckout.orderId : null,
      orderNumber:
        typeof prevCheckout?.orderNumber === 'string' ? prevCheckout.orderNumber : null,
      paymentIdempotencyKey:
        typeof prevCheckout?.paymentIdempotencyKey === 'string'
          ? prevCheckout.paymentIdempotencyKey
          : null,
      paymentId:
        typeof prevCheckout?.paymentId === 'string' ? prevCheckout.paymentId : null,
    },
    previousOrder: prevOrder,
  }
}

export const useCartStore = create<CartStore>()(
  persist<CartStore, [], [], PersistedCart>(
    (set, get) => ({
      restaurantSlug: null,
      items: [],
      checkout: emptyCheckoutProgress(),
      previousOrder: null,
      addItem: (restaurantSlug, menuItemId) => {
        const cleanSlug = typeof restaurantSlug === 'string' ? restaurantSlug.trim() : ''
        const cleanItemId = typeof menuItemId === 'string' ? menuItemId.trim() : ''
        if (!cleanSlug || !cleanItemId) {
          return 'invalid-input'
        }

        const current = get()
        if (
          current.restaurantSlug !== null &&
          current.restaurantSlug !== cleanSlug
        ) {
          return 'different-restaurant'
        }

        const existingItem = current.items.find(
          (item) => item.menuItemId === cleanItemId,
        )
        if (existingItem && existingItem.quantity >= MAX_ITEM_QUANTITY) {
          return 'quantity-limit'
        }

        const baseCheckout =
          current.items.length === 0
            ? { ...emptyCheckoutProgress(), ownerId: current.checkout.ownerId }
            : current.checkout
        const { nextCheckout, nextPreviousOrder } = detachBoundOrder(
          baseCheckout,
          current.items.length === 0 ? null : current.previousOrder,
        )

        set({
          restaurantSlug: cleanSlug,
          checkout: nextCheckout,
          previousOrder: nextPreviousOrder,
          items: existingItem
            ? current.items.map((item) =>
                item.menuItemId === cleanItemId
                  ? { ...item, quantity: item.quantity + 1 }
                  : item,
              )
            : [...current.items, { menuItemId: cleanItemId, quantity: 1 }],
        })
        return 'added'
      },
      replaceCartWithItem: (restaurantSlug, menuItemId) => {
        const cleanSlug = typeof restaurantSlug === 'string' ? restaurantSlug.trim() : ''
        const cleanItemId = typeof menuItemId === 'string' ? menuItemId.trim() : ''
        if (!cleanSlug || !cleanItemId) {
          return
        }
        const current = get()
        const { nextPreviousOrder } = detachBoundOrder(
          current.checkout,
          current.previousOrder,
        )
        set({
          restaurantSlug: cleanSlug,
          items: [{ menuItemId: cleanItemId, quantity: 1 }],
          checkout: {
            ...emptyCheckoutProgress(),
            ownerId: current.checkout.ownerId,
          },
          previousOrder: nextPreviousOrder,
        })
      },
      decrementItem: (menuItemId) => {
        set((state) => {
          const existing = state.items.find((item) => item.menuItemId === menuItemId)
          if (!existing) {
            return state
          }
          const items =
            existing.quantity <= 1
              ? state.items.filter((item) => item.menuItemId !== menuItemId)
              : state.items.map((item) =>
                  item.menuItemId === menuItemId
                    ? { ...item, quantity: item.quantity - 1 }
                    : item,
                )
          const { nextCheckout, nextPreviousOrder } = detachBoundOrder(
            state.checkout,
            state.previousOrder,
          )
          return {
            items,
            restaurantSlug: items.length === 0 ? null : state.restaurantSlug,
            checkout:
              items.length === 0
                ? { ...emptyCheckoutProgress(), ownerId: nextCheckout.ownerId }
                : nextCheckout,
            previousOrder: items.length === 0 ? null : nextPreviousOrder,
          }
        })
      },
      setQuantity: (menuItemId, quantity) => {
        if (!isValidCartQuantity(quantity)) {
          return
        }
        set((state) => {
          const existing = state.items.find((item) => item.menuItemId === menuItemId)
          if (!existing || existing.quantity === quantity) {
            return state
          }
          const { nextCheckout, nextPreviousOrder } = detachBoundOrder(
            state.checkout,
            state.previousOrder,
          )
          return {
            checkout: nextCheckout,
            previousOrder: nextPreviousOrder,
            items: state.items.map((item) =>
              item.menuItemId === menuItemId ? { ...item, quantity } : item,
            ),
          }
        })
      },
      removeItem: (menuItemId) => {
        set((state) => {
          const items = state.items.filter(
            (item) => item.menuItemId !== menuItemId,
          )
          if (items.length === state.items.length) {
            return state
          }
          const { nextCheckout, nextPreviousOrder } = detachBoundOrder(
            state.checkout,
            state.previousOrder,
          )
          return {
            items,
            restaurantSlug: items.length === 0 ? null : state.restaurantSlug,
            checkout:
              items.length === 0
                ? { ...emptyCheckoutProgress(), ownerId: nextCheckout.ownerId }
                : nextCheckout,
            previousOrder: items.length === 0 ? null : nextPreviousOrder,
          }
        })
      },
      clearCart: () =>
        set((state) => ({
          restaurantSlug: null,
          items: [],
          checkout: {
            ...emptyCheckoutProgress(),
            ownerId: state.checkout.ownerId,
          },
          previousOrder: null,
        })),
      clearPurchasedCart: () =>
        set({
          restaurantSlug: null,
          items: [],
          previousOrder: null,
        }),
      clearPreviousOrder: () => set({ previousOrder: null }),
      setCheckoutProgress: (progress) =>
        set((state) => {
          const nextLocationType =
            'orderLocationType' in progress
              ? (progress.orderLocationType ?? null)
              : state.checkout.orderLocationType
          const normalizedProgress: Partial<CheckoutProgress> =
            nextLocationType === 'campus'
              ? { ...progress, customerLocation: CAMPUS_FIXED_PICKUP_LOCATION }
              : progress
          const touchesOrderMetadata =
            'orderIdempotencyKey' in normalizedProgress ||
            'orderId' in normalizedProgress ||
            'paymentIdempotencyKey' in normalizedProgress ||
            'paymentId' in normalizedProgress
          const changesDraftPayload =
            ('orderLocationType' in normalizedProgress &&
              normalizedProgress.orderLocationType !== state.checkout.orderLocationType) ||
            ('customerLocation' in normalizedProgress &&
              normalizedProgress.customerLocation !== state.checkout.customerLocation) ||
            ('specialInstructions' in normalizedProgress &&
              normalizedProgress.specialInstructions !== state.checkout.specialInstructions)

          if (!touchesOrderMetadata && changesDraftPayload) {
            const { nextCheckout, nextPreviousOrder } = detachBoundOrder(
              state.checkout,
              state.previousOrder,
            )
            return {
              checkout: { ...nextCheckout, ...normalizedProgress },
              previousOrder: nextPreviousOrder,
            }
          }
          return {
            checkout: { ...state.checkout, ...normalizedProgress },
            previousOrder:
              'orderId' in normalizedProgress && normalizedProgress.orderId
                ? null
                : state.previousOrder,
          }
        }),
      setCheckoutOwner: (ownerId) =>
        set((state) => {
          const nextPreviousOrder =
            state.previousOrder && state.previousOrder.ownerId === ownerId
              ? state.previousOrder
              : null
          if (state.checkout.ownerId === ownerId) {
            return nextPreviousOrder === state.previousOrder
              ? state
              : { previousOrder: nextPreviousOrder }
          }
          if (
            state.checkout.ownerId === null &&
            !state.checkout.orderId &&
            !state.checkout.orderIdempotencyKey
          ) {
            return {
              checkout: {
                ...state.checkout,
                ownerId,
              },
              previousOrder: nextPreviousOrder,
            }
          }
          return {
            checkout: {
              ...emptyCheckoutProgress(),
              ownerId,
            },
            previousOrder: nextPreviousOrder,
          }
        }),
      detachOrderForModification: (previous) =>
        set((state) => {
          const { nextCheckout, nextPreviousOrder } = detachBoundOrder(
            state.checkout,
            previous ?? state.previousOrder,
          )
          return {
            checkout: nextCheckout,
            previousOrder: previous ?? nextPreviousOrder,
          }
        }),
      resetCheckout: () => set({ checkout: emptyCheckoutProgress(), previousOrder: null }),
    }),
    {
      name: 'bitelane-customer-cart',
      version: 6,
      migrate: (persistedState) => sanitizePersistedCart(persistedState),
      merge: (persistedState, currentState) => ({
        ...currentState,
        ...sanitizePersistedCart(persistedState),
      }),
      partialize: (state) => ({
        restaurantSlug: state.restaurantSlug,
        items: state.items,
        checkout: state.checkout,
        previousOrder: state.previousOrder,
      }),
    },
  ),
)
