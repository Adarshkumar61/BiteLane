import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { OrderLocationType } from '@/types'

const MAX_ITEM_QUANTITY = 99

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

export const useCartStore = create<CartStore>()(
  persist<CartStore, [], [], PersistedCart>(
    (set, get) => ({
      restaurantSlug: null,
      items: [],
      checkout: emptyCheckoutProgress(),
      addItem: (restaurantSlug, menuItemId) => {
        const current = get()
        if (isCheckoutCartLocked(current.checkout, current.items.length)) {
          return 'checkout-locked'
        }
        if (
          current.restaurantSlug !== null &&
          current.restaurantSlug !== restaurantSlug
        ) {
          return 'different-restaurant'
        }

        const existingItem = current.items.find(
          (item) => item.menuItemId === menuItemId,
        )
        if (existingItem && existingItem.quantity >= MAX_ITEM_QUANTITY) {
          return 'quantity-limit'
        }

        set({
          restaurantSlug,
          checkout: emptyCheckoutProgress(),
          items: existingItem
            ? current.items.map((item) =>
                item.menuItemId === menuItemId
                  ? { ...item, quantity: item.quantity + 1 }
                  : item,
              )
            : [...current.items, { menuItemId, quantity: 1 }],
        })
        return 'added'
      },
      replaceCartWithItem: (restaurantSlug, menuItemId) => {
        const current = get()
        if (isCheckoutCartLocked(current.checkout, current.items.length)) {
          return
        }
        set({
          restaurantSlug,
          items: [{ menuItemId, quantity: 1 }],
          checkout: emptyCheckoutProgress(),
        })
      },
      setQuantity: (menuItemId, quantity) => {
        if (
          !Number.isInteger(quantity) ||
          quantity < 1 ||
          quantity > MAX_ITEM_QUANTITY
        ) {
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
      version: 4,
      migrate: (persistedState) => {
        const previous = (persistedState ?? {}) as Partial<PersistedCart> & {
          checkout?: Partial<CheckoutProgress>
        }
        const prevCheckout = previous.checkout
        const orderLocationType =
          prevCheckout?.orderLocationType === 'campus' ||
          prevCheckout?.orderLocationType === 'outside'
            ? prevCheckout.orderLocationType
            : null
        return {
          restaurantSlug: previous.restaurantSlug ?? null,
          items: Array.isArray(previous.items) ? previous.items : [],
          checkout: {
            ...emptyCheckoutProgress(),
            ...(prevCheckout ?? {}),
            orderLocationType,
            customerLocation:
              typeof prevCheckout?.customerLocation === 'string'
                ? prevCheckout.customerLocation
                : '',
            specialInstructions:
              typeof prevCheckout?.specialInstructions === 'string'
                ? prevCheckout.specialInstructions
                : '',
          },
        }
      },
      partialize: (state) => ({
        restaurantSlug: state.restaurantSlug,
        items: state.items,
        checkout: state.checkout,
      }),
    },
  ),
)
