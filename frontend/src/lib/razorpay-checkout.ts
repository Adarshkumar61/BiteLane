export type RazorpayCheckoutResult = {
  razorpay_order_id: string
  razorpay_payment_id: string
  razorpay_signature: string
}

export type RazorpayPaymentFailure = {
  error?: {
    description?: string
    metadata?: {
      order_id?: string
      payment_id?: string
    }
  }
}

export type RazorpayCheckoutOptions = {
  key: string
  amount: number
  currency: string
  name: string
  description: string
  order_id: string
  prefill?: {
    name?: string
    email?: string
    contact?: string
  }
  notes?: Record<string, string>
  retry?: {
    enabled: boolean
  }
  theme?: {
    color?: string
  }
  handler: (result: RazorpayCheckoutResult) => void
  modal: {
    ondismiss: () => void
  }
}

type RazorpayInstance = {
  open: () => void
  on: (
    event: 'payment.failed',
    handler: (failure: RazorpayPaymentFailure) => void,
  ) => void
}

type RazorpayConstructor = new (
  options: RazorpayCheckoutOptions,
) => RazorpayInstance

declare global {
  interface Window {
    Razorpay?: RazorpayConstructor
  }
}

let checkoutScriptPromise: Promise<void> | null = null

export function loadRazorpayCheckout(): Promise<void> {
  if (window.Razorpay) {
    return Promise.resolve()
  }
  if (checkoutScriptPromise) {
    return checkoutScriptPromise
  }

  checkoutScriptPromise = new Promise((resolve, reject) => {
    const script = document.createElement('script')
    script.src = 'https://checkout.razorpay.com/v1/checkout.js'
    script.async = true
    script.dataset.razorpayCheckout = 'true'
    script.onload = () => {
      if (window.Razorpay) {
        resolve()
      } else {
        checkoutScriptPromise = null
        reject(new Error('Razorpay Checkout did not initialize.'))
      }
    }
    script.onerror = () => {
      checkoutScriptPromise = null
      script.remove()
      reject(new Error('Razorpay Checkout could not be loaded.'))
    }
    document.head.appendChild(script)
  })

  return checkoutScriptPromise
}

export function openRazorpayCheckout(
  options: RazorpayCheckoutOptions,
  onFailure: (failure: RazorpayPaymentFailure) => void,
): void {
  if (!window.Razorpay) {
    throw new Error('Razorpay Checkout has not been loaded.')
  }
  const checkout = new window.Razorpay(options)
  checkout.on('payment.failed', onFailure)
  checkout.open()
}
