import { beforeEach, describe, expect, it } from 'vitest'
import { useCartStore } from '@/stores/cart-store'

describe('useCartStore persistence and migration', () => {
  beforeEach(() => {
    localStorage.clear()
    useCartStore.getState().resetCheckout()
    useCartStore.getState().clearCart()
  })

  it('locks cart mutations once order checkout starts and unlocks after clearPurchasedCart', () => {
    const store = useCartStore.getState()
    expect(store.addItem('campus-cafe', 'item-1')).toBe('added')
    store.setQuantity('item-1', 2)
    expect(useCartStore.getState().items).toEqual([{ menuItemId: 'item-1', quantity: 2 }])

    store.setCheckoutProgress({
      ownerId: 'user-1',
      orderIdempotencyKey: 'order-key-1',
      orderId: 'order-1',
    })

    expect(useCartStore.getState().addItem('campus-cafe', 'item-2')).toBe('checkout-locked')
    useCartStore.getState().replaceCartWithItem('other-cafe', 'item-3')
    useCartStore.getState().setQuantity('item-1', 5)
    useCartStore.getState().removeItem('item-1')
    useCartStore.getState().clearCart()

    expect(useCartStore.getState().items).toEqual([{ menuItemId: 'item-1', quantity: 2 }])
    expect(useCartStore.getState().checkout.orderId).toBe('order-1')
    expect(useCartStore.getState().checkout.orderIdempotencyKey).toBe('order-key-1')

    useCartStore.getState().clearPurchasedCart()
    expect(useCartStore.getState().items).toEqual([])
    expect(useCartStore.getState().addItem('other-cafe', 'item-3')).toBe('added')
    expect(useCartStore.getState().checkout.orderId).toBeNull()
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

  it('enforces integer quantities 1-20, decrements to removal, and sanitizes malformed persisted carts without losing valid items', async () => {
    const store = useCartStore.getState()
    expect(store.addItem('', 'item-1')).toBe('invalid-input')
    expect(store.addItem('campus-cafe', '')).toBe('invalid-input')

    expect(store.addItem('campus-cafe', 'item-1')).toBe('added')
    // Reject invalid quantities.
    store.setQuantity('item-1', 0)
    store.setQuantity('item-1', -3)
    store.setQuantity('item-1', 1.5)
    store.setQuantity('item-1', Number.NaN)
    store.setQuantity('item-1', 21)
    expect(useCartStore.getState().items).toEqual([{ menuItemId: 'item-1', quantity: 1 }])

    // Cap increments at 20.
    store.setQuantity('item-1', 20)
    expect(useCartStore.getState().items).toEqual([{ menuItemId: 'item-1', quantity: 20 }])
    expect(useCartStore.getState().addItem('campus-cafe', 'item-1')).toBe('quantity-limit')

    // Decrement down to 0 removes item cleanly.
    store.setQuantity('item-1', 1)
    store.decrementItem('item-1')
    expect(useCartStore.getState().items).toEqual([])
    expect(useCartStore.getState().restaurantSlug).toBeNull()

    // Sanitize malformed localStorage entries while preserving valid guest items across version migration.
    localStorage.setItem(
      'bitelane-customer-cart',
      JSON.stringify({
        state: {
          restaurantSlug: 'campus-cafe',
          items: [
            { menuItemId: 'item-valid', quantity: 3, price: '0.01' },
            { menuItemId: 'item-valid', quantity: 5 },
            { menuItemId: 'item-zero', quantity: 0 },
            { menuItemId: 'item-over', quantity: 25 },
            { menuItemId: 'item-float', quantity: 1.5 },
            { menuItemId: '', quantity: 2 },
            null,
          ],
          checkout: {
            orderLocationType: 'invalid-type',
            customerLocation: 123,
          },
        },
        version: 4,
      }),
    )

    await useCartStore.persist.rehydrate()
    const sanitized = useCartStore.getState()
    expect(sanitized.restaurantSlug).toBe('campus-cafe')
    expect(sanitized.items).toEqual([{ menuItemId: 'item-valid', quantity: 3 }])
    expect(sanitized.checkout.orderLocationType).toBeNull()
    expect(sanitized.checkout.customerLocation).toBe('')
  })
})
