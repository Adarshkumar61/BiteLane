import { beforeEach, describe, expect, it } from 'vitest'
import { useCartStore } from '@/stores/cart-store'

describe('useCartStore persistence and migration', () => {
  beforeEach(() => {
    localStorage.clear()
    useCartStore.getState().clearCart()
  })

  it('migrates persisted v2 cart checkout without losing items or checkout progress', async () => {
    localStorage.setItem(
      'bitelane-customer-cart',
      JSON.stringify({
        state: {
          restaurantSlug: 'campus-cafe',
          items: [{ menuItemId: 'item-1', quantity: 2 }],
          checkout: {
            ownerId: 'user-1',
            orderIdempotencyKey: 'order-key-1',
            orderId: 'order-1',
            orderNumber: 'BL-123',
            paymentIdempotencyKey: null,
            paymentId: null,
          },
        },
        version: 2,
      }),
    )

    await useCartStore.persist.rehydrate()
    const state = useCartStore.getState()

    expect(state.restaurantSlug).toBe('campus-cafe')
    expect(state.items).toEqual([{ menuItemId: 'item-1', quantity: 2 }])
    expect(state.checkout.orderId).toBe('order-1')
    expect(state.checkout.orderLocationType).toBeNull()
    expect(state.checkout.customerLocation).toBe('')
  })

  it('hydrates persisted v3 pickup location and resets checkout when cart items change', async () => {
    localStorage.setItem(
      'bitelane-customer-cart',
      JSON.stringify({
        state: {
          restaurantSlug: 'campus-cafe',
          items: [{ menuItemId: 'item-1', quantity: 1 }],
          checkout: {
            ownerId: 'user-1',
            orderLocationType: 'outside',
            customerLocation: 'Opposite East Gate',
            orderIdempotencyKey: null,
            orderId: null,
            orderNumber: null,
            paymentIdempotencyKey: null,
            paymentId: null,
          },
        },
        version: 3,
      }),
    )

    await useCartStore.persist.rehydrate()
    expect(useCartStore.getState().checkout.orderLocationType).toBe('outside')
    expect(useCartStore.getState().checkout.customerLocation).toBe('Opposite East Gate')

    useCartStore.getState().setQuantity('item-1', 2)
    expect(useCartStore.getState().checkout.orderLocationType).toBeNull()
    expect(useCartStore.getState().checkout.customerLocation).toBe('')
  })
})
