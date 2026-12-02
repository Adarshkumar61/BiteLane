import { create } from 'zustand'
import { persist } from 'zustand/middleware'

const MAX_ITEM_QUANTITY = 99

export type CartLine = {
  menuItemId: string
  quantity: number
}

type CartData = {
  restaurantSlug: string | null
  items: CartLine[]
}

type AddItemResult = 'added' | 'different-restaurant' | 'quantity-limit'

type CartStore = CartData & {
  addItem: (restaurantSlug: string, menuItemId: string) => AddItemResult
  replaceCartWithItem: (restaurantSlug: string, menuItemId: string) => void
  setQuantity: (menuItemId: string, quantity: number) => void
  removeItem: (menuItemId: string) => void
  clearCart: () => void
}

type PersistedCart = Pick<CartData, 'restaurantSlug' | 'items'>

export const useCartStore = create<CartStore>()(
  persist<CartStore, [], [], PersistedCart>(
    (set, get) => ({
      restaurantSlug: null,
      items: [],
      addItem: (restaurantSlug, menuItemId) => {
        const current = get()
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
        set({
          restaurantSlug,
          items: [{ menuItemId, quantity: 1 }],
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
        set((state) => ({
          items: state.items.map((item) =>
            item.menuItemId === menuItemId ? { ...item, quantity } : item,
          ),
        }))
      },
      removeItem: (menuItemId) => {
        set((state) => {
          const items = state.items.filter(
            (item) => item.menuItemId !== menuItemId,
          )
          return {
            items,
            restaurantSlug: items.length === 0 ? null : state.restaurantSlug,
          }
        })
      },
      clearCart: () => set({ restaurantSlug: null, items: [] }),
    }),
    {
      name: 'bitelane-customer-cart',
      version: 1,
      partialize: (state) => ({
        restaurantSlug: state.restaurantSlug,
        items: state.items,
      }),
    },
  ),
)
