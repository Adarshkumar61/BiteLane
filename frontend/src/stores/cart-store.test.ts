import { beforeEach, describe, expect, it } from 'vitest'
import { useCartStore } from '@/stores/cart-store'

describe('useCartStore persistence and migration', () => {
  beforeEach(() => {
    localStorage.clear()
    useCartStore.getState().resetCheckout()
    useCartStore.getState().clearCart()
  })

  it('never locks cart mutations when order checkout starts, detaches bound order state, and keeps previousOrder separate', () => {
    const store = useCartStore.getState()
    expect(store.addItem('campus-cafe', 'item-1')).toBe('added')
    store.setQuantity('item-1', 2)
    expect(useCartStore.getState().items).toEqual([{ menuItemId: 'item-1', quantity: 2 }])

    store.setCheckoutProgress({
      ownerId: 'user-1',
      orderLocationType: 'campus',
      customerLocation: 'Library Courtyard',
      specialInstructions: 'No onions',
      orderIdempotencyKey: 'order-key-1',
      orderId: 'order-1',
      orderNumber: 'BL-ORDER1',
      paymentId: 'pay-1',
      paymentIdempotencyKey: 'pay-key-1',
    })

    // Adding, incrementing, decrementing, and removing remain unlocked.
    expect(useCartStore.getState().addItem('campus-cafe', 'item-2')).toBe('added')
    expect(useCartStore.getState().items).toEqual([
      { menuItemId: 'item-1', quantity: 2 },
      { menuItemId: 'item-2', quantity: 1 },
    ])
    // Modifying the cart detaches bound order/payment keys while preserving editable location and recording previousOrder.
    expect(useCartStore.getState().checkout.orderId).toBeNull()
    expect(useCartStore.getState().checkout.orderIdempotencyKey).toBeNull()
    expect(useCartStore.getState().checkout.paymentId).toBeNull()
    expect(useCartStore.getState().checkout.paymentIdempotencyKey).toBeNull()
    expect(useCartStore.getState().checkout.orderLocationType).toBe('campus')
    expect(useCartStore.getState().checkout.customerLocation).toBe('Library Courtyard')
    expect(useCartStore.getState().previousOrder).toEqual({
      ownerId: 'user-1',
      orderId: 'order-1',
      orderNumber: 'BL-ORDER1',
      paymentId: 'pay-1',
    })

    useCartStore.getState().setQuantity('item-1', 5)
    useCartStore.getState().decrementItem('item-2')
    expect(useCartStore.getState().items).toEqual([{ menuItemId: 'item-1', quantity: 5 }])
    useCartStore.getState().removeItem('item-1')
    expect(useCartStore.getState().items).toEqual([])

    // Replacing cart or switching pickup location never blocks even when another order was bound.
    expect(useCartStore.getState().addItem('campus-cafe', 'item-1')).toBe('added')
    useCartStore.getState().setCheckoutProgress({
      ownerId: 'user-1',
      orderIdempotencyKey: 'order-key-2',
      orderId: 'order-2',
      orderLocationType: 'campus',
      customerLocation: 'Main Gate',
    })
    useCartStore.getState().setCheckoutProgress({
      orderLocationType: 'outside',
      customerLocation: 'East Gate',
    })
    expect(useCartStore.getState().checkout.orderId).toBeNull()
    expect(useCartStore.getState().checkout.orderIdempotencyKey).toBeNull()
    expect(useCartStore.getState().previousOrder?.orderId).toBe('order-2')

    useCartStore.getState().replaceCartWithItem('other-cafe', 'item-3')
    expect(useCartStore.getState().restaurantSlug).toBe('other-cafe')
    expect(useCartStore.getState().items).toEqual([{ menuItemId: 'item-3', quantity: 1 }])

    useCartStore.getState().clearCart()
    expect(useCartStore.getState().items).toEqual([])
    expect(useCartStore.getState().restaurantSlug).toBeNull()
    expect(useCartStore.getState().previousOrder).toBeNull()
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

  it('hydrates persisted v3 pickup location, keeps editable location on item edits, and clears bound order keys', async () => {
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
            orderIdempotencyKey: 'order-key-v3',
            orderId: 'order-v3',
            orderNumber: 'BL-V3',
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
    expect(useCartStore.getState().checkout.orderLocationType).toBe('outside')
    expect(useCartStore.getState().checkout.customerLocation).toBe('Opposite East Gate')
    expect(useCartStore.getState().checkout.orderId).toBeNull()
    expect(useCartStore.getState().checkout.orderIdempotencyKey).toBeNull()
    expect(useCartStore.getState().previousOrder?.orderId).toBe('order-v3')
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
