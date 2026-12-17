import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { OrderLocationType } from '@/types'

export const MAX_ITEM_QUANTITY = 20

export type CartLine = {
  menuItemId: string
  quantity: number
}

type CartData = {
  restaurantSlug: string | null
  items: CartLine[]
  checkout: CheckoutProgress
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

type AddItemResult =
  | 'added'
  | 'different-restaurant'
  | 'quantity-limit'
  | 'checkout-locked'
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

export function isCheckoutCartLocked(
  checkout: Pick<CheckoutProgress, 'orderId' | 'orderIdempotencyKey'>,
  itemCount?: number,
): boolean {
  const hasOrderStarted = Boolean(
    checkout.orderId || checkout.orderIdempotencyKey,
  )
  return itemCount === undefined
    ? hasOrderStarted
    : itemCount > 0 && hasOrderStarted
}

type CartStore = CartData & {
  addItem: (restaurantSlug: string, menuItemId: string) => AddItemResult
  replaceCartWithItem: (restaurantSlug: string, menuItemId: string) => void
  decrementItem: (menuItemId: string) => void
  setQuantity: (menuItemId: string, quantity: number) => void
  removeItem: (menuItemId: string) => void
  clearCart: () => void
  clearPurchasedCart: () => void
  setCheckoutProgress: (progress: Partial<CheckoutProgress>) => void
  setCheckoutOwner: (ownerId: string) => void
  resetCheckout: () => void
}

type PersistedCart = Pick<CartData, 'restaurantSlug' | 'items' | 'checkout'>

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

function sanitizePersistedCart(persistedState: unknown): PersistedCart {
  const previous =
    typeof persistedState === 'object' && persistedState !== null
      ? (persistedState as Partial<PersistedCart> & {
          checkout?: Partial<CheckoutProgress>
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

  const empty = emptyCheckoutProgress()
  return {
    restaurantSlug: cleanItems.length > 0 ? cleanRestaurantSlug : null,
    items: cleanItems,
    checkout: {
      ...empty,
      ownerId: typeof prevCheckout?.ownerId === 'string' ? prevCheckout.ownerId : null,
      orderLocationType,
      customerLocation:
        typeof prevCheckout?.customerLocation === 'string'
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
  }
}

export const useCartStore = create<CartStore>()(
  persist<CartStore, [], [], PersistedCart>(
    (set, get) => ({
      restaurantSlug: null,
      items: [],
      checkout: emptyCheckoutProgress(),
      addItem: (restaurantSlug, menuItemId) => {
        const cleanSlug = typeof restaurantSlug === 'string' ? restaurantSlug.trim() : ''
        const cleanItemId = typeof menuItemId === 'string' ? menuItemId.trim() : ''
        if (!cleanSlug || !cleanItemId) {
          return 'invalid-input'
        }

        const current = get()
        if (isCheckoutCartLocked(current.checkout, current.items.length)) {
          return 'checkout-locked'
        }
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

        set({
          restaurantSlug: cleanSlug,
          checkout: emptyCheckoutProgress(),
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
        if (isCheckoutCartLocked(current.checkout, current.items.length)) {
          return
        }
        set({
          restaurantSlug: cleanSlug,
          items: [{ menuItemId: cleanItemId, quantity: 1 }],
          checkout: emptyCheckoutProgress(),
        })
      },
      decrementItem: (menuItemId) => {
        set((state) => {
          if (isCheckoutCartLocked(state.checkout, state.items.length)) {
            return state
          }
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
          return {
            items,
            restaurantSlug: items.length === 0 ? null : state.restaurantSlug,
            checkout: emptyCheckoutProgress(),
          }
        })
      },
      setQuantity: (menuItemId, quantity) => {
        if (!isValidCartQuantity(quantity)) {
          return
        }
        set((state) => {
          if (isCheckoutCartLocked(state.checkout, state.items.length)) {
            return state
          }
          return {
            checkout: emptyCheckoutProgress(),
            items: state.items.map((item) =>
              item.menuItemId === menuItemId ? { ...item, quantity } : item,
            ),
          }
        })
      },
      removeItem: (menuItemId) => {
        set((state) => {
          if (isCheckoutCartLocked(state.checkout, state.items.length)) {
            return state
          }
          const items = state.items.filter(
            (item) => item.menuItemId !== menuItemId,
          )
          return {
            items,
            restaurantSlug: items.length === 0 ? null : state.restaurantSlug,
            checkout: emptyCheckoutProgress(),
          }
        })
      },
      clearCart: () =>
        set((state) => {
          if (isCheckoutCartLocked(state.checkout, state.items.length)) {
            return state
          }
          return {
            restaurantSlug: null,
            items: [],
            checkout: emptyCheckoutProgress(),
          }
        }),
      clearPurchasedCart: () =>
        set({
          restaurantSlug: null,
          items: [],
        }),
      setCheckoutProgress: (progress) =>
        set((state) => ({
          checkout: { ...state.checkout, ...progress },
        })),
      setCheckoutOwner: (ownerId) =>
        set((state) => {
          if (state.checkout.ownerId === ownerId) {
            return state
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
            }
          }
          return {
            checkout: {
              ...emptyCheckoutProgress(),
              ownerId,
            },
          }
        }),
      resetCheckout: () => set({ checkout: emptyCheckoutProgress() }),
    }),
    {
      name: 'bitelane-customer-cart',
      version: 5,
      migrate: (persistedState) => sanitizePersistedCart(persistedState),
      merge: (persistedState, currentState) => ({
        ...currentState,
        ...sanitizePersistedCart(persistedState),
      }),
      partialize: (state) => ({
        restaurantSlug: state.restaurantSlug,
        items: state.items,
        checkout: state.checkout,
      }),
    },
  ),
)
