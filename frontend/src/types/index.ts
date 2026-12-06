export type UserRole = 'customer' | 'admin'
export type RestaurantMemberRole = 'owner' | 'manager' | 'staff'
export type RestaurantStatus = 'pending' | 'approved' | 'rejected' | 'suspended'

export type Profile = {
  id: string
  full_name: string | null
  email: string | null
  phone: string | null
  phone_verified: boolean
  verified_phone: string | null
  phone_verified_at: string | null
  default_location_type: OrderLocationType | null
  default_location: string | null
  profile_completed: boolean
  profile_completed_at: string | null
  has_restaurant_access?: boolean
  role: UserRole
}

export type ProfileUpdateInput = {
  full_name: string
  phone: string
  default_location_type: OrderLocationType
  default_location: string
}

export type RestaurantApplication = {
  id: string
  name: string
  slug: string
  description: string | null
  address: string | null
  phone: string | null
  status: RestaurantStatus
  created_at: string
  updated_at: string
}

export type RestaurantApplicationInput = {
  name: string
  description: string | null
  address: string | null
  phone: string | null
}

export type RestaurantMembership = {
  id: string
  name: string
  status: RestaurantStatus
  role: RestaurantMemberRole
}

export type RestaurantProfile = {
  id: string
  name: string
  slug: string
  description: string | null
  address: string | null
  phone: string | null
  logo_url: string | null
  status: RestaurantStatus
  created_at: string
  updated_at: string
}

export type RestaurantProfileUpdate = {
  name?: string
  description?: string | null
  address?: string | null
  phone?: string | null
}

export type MenuCategory = {
  id: string
  restaurant_id: string
  name: string
  display_order: number
  is_active: boolean
}

export type MenuCategoryCreate = {
  name: string
  display_order: number
}

export type MenuCategoryUpdate = {
  name?: string
  display_order?: number
  is_active?: boolean
}

export type RestaurantMenuItem = {
  id: string
  restaurant_id: string
  category_id: string | null
  name: string
  description: string | null
  price: string
  image_url: string | null
  is_available: boolean
}

export type RestaurantMenuItemCreate = {
  name: string
  description: string | null
  price: string
  image_url: string | null
  category_id: string | null
}

export type RestaurantMenuItemUpdate = Partial<RestaurantMenuItemCreate>

export type PublicRestaurant = {
  name: string
  slug: string
  description: string | null
  address: string | null
  logo_url: string | null
}

export type PublicMenuItem = {
  id: string
  name: string
  description: string | null
  price: string
  image_url: string | null
}

export type PublicMenuCategory = {
  name: string
  display_order: number
  items: PublicMenuItem[]
}

export type PublicRestaurantMenu = {
  restaurant: PublicRestaurant
  categories: PublicMenuCategory[]
  uncategorized_items: PublicMenuItem[]
}

export type OrderStatus =
  | 'pending_acceptance'
  | 'accepted'
  | 'preparing'
  | 'ready_for_pickup'
  | 'completed'
  | 'rejected'
  | 'cancelled'
  | 'expired'

export type PaymentStatus =
  | 'pending'
  | 'success'
  | 'failed'
  | 'refunded'
  | 'reconciliation_required'

export type PaymentAttemptStatus =
  | 'pending'
  | 'success'
  | 'failed'
  | 'refunded'
  | 'expired'
  | 'late_captured'

export type PaymentAttempt = {
  id: string
  order_id: string
  attempt_status: PaymentAttemptStatus
  order_status: OrderStatus
  order_payment_status: PaymentStatus
  amount: string
  currency: string
  expires_at: string
  checkout: {
    key: string
    order_id: string
    amount: number
    currency: string
  } | null
  requires_reconciliation: boolean
  message: string | null
}

export type CheckoutVerification = {
  razorpay_order_id: string
  razorpay_payment_id: string
  razorpay_signature?: string
}

export type OrderLocationType = 'campus' | 'outside'

export type OrderCreateRequest = {
  restaurant_slug: string
  items: Array<{
    menu_item_id: string
    quantity: number
  }>
  order_location_type: OrderLocationType
  customer_location: string
  special_instructions?: string | null
}

export type OrderItemSnapshot = {
  menu_item_id: string | null
  item_name: string
  unit_price: string
  quantity: number
  line_total: string
}

export type RefundSource =
  | 'restaurant_rejection'
  | 'auto_cancel_timeout'
  | 'admin_manual'

export type CustomerOrderRefund = {
  status: string
  source?: RefundSource | null
  amount: string
  currency: string
  reason: string
  created_at: string
  processed_at: string | null
}

export type CustomerOrder = {
  id: string
  order_number: string
  restaurant: {
    name: string
    slug: string
  }
  subtotal: string
  commission_amount: string
  restaurant_amount: string
  total_amount: string
  order_status: OrderStatus
  payment_status: PaymentStatus
  order_location_type: OrderLocationType | null
  customer_location: string | null
  special_instructions: string | null
  created_at: string
  updated_at: string
  paid_at?: string | null
  acceptance_deadline_at?: string | null
  cancellation_reason?: string | null
  items: OrderItemSnapshot[]
  refund?: CustomerOrderRefund | null
  pickup_code?: string | null
  pickup_code_expires_at?: string | null
  pickup_code_redeemed_at?: string | null
  pickup_code_disabled?: boolean
  pickup_code_reissued_at?: string | null
}

export type CustomerPickupCode = {
  order_id: string
  order_number: string
  order_status: OrderStatus
  pickup_code: string | null
  expires_at: string | null
  redeemed_at: string | null
  disabled?: boolean
  reissued_at?: string | null
}

export type RestaurantOrderItem = {
  item_name: string
  unit_price: string
  quantity: number
  line_total: string
}

export type RestaurantOrder = {
  id: string
  order_number: string
  restaurant_id: string
  total_amount: string
  order_status: OrderStatus
  payment_status: PaymentStatus
  order_location_type: OrderLocationType | null
  customer_location: string | null
  special_instructions: string | null
  created_at: string
  updated_at: string
  paid_at?: string | null
  acceptance_deadline_at?: string | null
  cancellation_reason?: string | null
  pickup_expires_at: string | null
  pickup_redeemed_at: string | null
  pickup_locked_until: string | null
  pickup_disabled_at?: string | null
  pickup_failed_attempts?: number
  pickup_reissued_at?: string | null
  pickup_reissue_count?: number
  items: RestaurantOrderItem[]
}

export type PushStatus = {
  push_configured: boolean
  vapid_public_key: string | null
  active_subscription_count: number
}

export type PushSubscriptionKeys = {
  p256dh: string
  auth: string
}

export type PushSubscriptionRegistration = {
  endpoint: string
  keys: PushSubscriptionKeys
  content_encoding: 'aes128gcm' | 'aesgcm'
  user_agent?: string | null
}

export type PushSubscriptionSummary = {
  id: string
  is_active: boolean
  content_encoding: string
  created_at: string
  last_seen_at: string
}

export type OrderRealtimeEventPayload = {
  event_id: string
  event_type: 'order.paid' | 'order.ready_for_pickup'
  order_id: string
  order_number: string
  restaurant_id: string
  order_status: OrderStatus
  paid_at?: string | null
  created_at?: string | null
}
