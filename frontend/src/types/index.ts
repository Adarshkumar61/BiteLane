export type UserRole = 'customer' | 'admin'
export type RestaurantMemberRole = 'owner' | 'manager' | 'staff'
export type RestaurantStatus = 'pending' | 'approved' | 'rejected' | 'suspended'
export type VendorType = 'shop' | 'restaurant' | 'street_food'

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

export type FssaiMode = 'fssai_number' | 'street_vending_cert' | 'help_apply'
export type FssaiStatus =
  | 'not_started'
  | 'pending_verification'
  | 'help_requested'
  | 'help_in_progress'
  | 'verified'
  | 'rejected'

export type RestaurantApplication = {
  id: string
  name: string
  slug: string
  vendor_type?: VendorType
  description: string | null
  address: string | null
  phone: string | null
  owner_full_name?: string | null
  fssai_mode?: FssaiMode | null
  fssai_status?: FssaiStatus
  fssai_number?: string | null
  fssai_holder_name?: string | null
  fssai_doc_path?: string | null
  fssai_verified_at?: string | null
  pan_masked?: string | null
  gst_number?: string | null
  vendor_type_verified_at?: string | null
  onboarding_step?: string | null
  onboarding_submitted_at?: string | null
  preferred_language?: 'en' | 'hi'
  agreement_version?: string | null
  agreement_accepted_at?: string | null
  agreement_commission_bps?: number | null
  current_commission_bps?: number
  menu_item_count?: number
  status: RestaurantStatus
  created_at: string
  updated_at: string
}

export type VendorInviteCreated = {
  id: string
  invite_token: string
  invite_path: string
  vendor_type_hint: VendorType | null
  expires_at: string
  created_at: string
}

export type VendorInviteSummary = {
  id: string
  vendor_type_hint: VendorType | null
  expires_at: string
  used_at: string | null
  used_by: string | null
  restaurant_id: string | null
  created_at: string
}

export type OnboardingPatchInput = {
  onboarding_step?: string
  preferred_language?: 'en' | 'hi'
  owner_full_name?: string
  phone?: string
  name?: string
  vendor_type?: VendorType
  description?: string | null
  address?: string | null
  fssai_mode?: FssaiMode
  fssai_number?: string
  fssai_holder_name?: string
  pan_number?: string
  gst_number?: string
  initial_item_name?: string
  initial_item_price?: string
  accept_agreement?: boolean
  agreement_version?: string
  submit?: boolean
}

export type RestaurantApplicationInput = {
  name: string
  vendor_type?: VendorType
  description: string | null
  address: string | null
  phone: string | null
  owner_full_name?: string | null
  fssai_number?: string | null
  pan_number?: string | null
  gst_number?: string | null
}

export type RestaurantMembership = {
  id: string
  name: string
  vendor_type?: VendorType
  status: RestaurantStatus
  role: RestaurantMemberRole
}

export type RestaurantDashboardSummary = {
  id: string
  name: string
  slug: string
  vendor_type?: VendorType
  status: RestaurantStatus
  role: RestaurantMemberRole
  pending_acceptance_count: number
  accepted_count: number
  preparing_count: number
  ready_for_pickup_count: number
  completed_count: number
  total_menu_items: number
  available_menu_items: number
  today_net_income?: string | number | null
  lifetime_net_income?: string | number | null
}

export type RestaurantProfile = {
  id: string
  name: string
  slug: string
  vendor_type?: VendorType
  vendor_type_verified_at?: string | null
  fssai_mode?: FssaiMode | null
  fssai_status?: FssaiStatus
  fssai_number?: string | null
  fssai_holder_name?: string | null
  fssai_verified_at?: string | null
  description: string | null
  address: string | null
  phone: string | null
  logo_url: string | null
  status: RestaurantStatus
  is_closed?: boolean
  opening_time?: string | null
  closing_time?: string | null
  closed_days?: string[]
  timezone?: string
  is_open_now?: boolean
  next_open_at?: string | null
  created_at: string
  updated_at: string
}

export type RestaurantProfileUpdate = {
  name?: string
  description?: string | null
  address?: string | null
  phone?: string | null
  is_closed?: boolean
  opening_time?: string | null
  closing_time?: string | null
  closed_days?: string[]
  timezone?: string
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

export type RestaurantMenuItemUpdate = Partial<RestaurantMenuItemCreate> & {
  is_available?: boolean
}

export type PublicRestaurant = {
  name: string
  slug: string
  vendor_type?: VendorType
  description: string | null
  address: string | null
  logo_url: string | null
  is_closed?: boolean
  opening_time?: string | null
  closing_time?: string | null
  closed_days?: string[]
  timezone?: string
  is_open_now?: boolean
  next_open_at?: string | null
  fssai_number?: string | null
  fssai_public_label?: string | null
}

export type MenuRealtimeEventPayload = {
  event_id?: string
  restaurant_slug?: string
  item_id?: string | null
  is_available?: boolean | null
  is_open_now?: boolean | null
  next_open_at?: string | null
  updated_at?: string
}

export type PublicMenuItem = {
  id: string
  name: string
  description: string | null
  price: string
  image_url: string | null
  is_available?: boolean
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
  image_url?: string | null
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
    vendor_type?: VendorType
    logo_url?: string | null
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
  pickup_otp_required?: boolean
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
  pickup_otp_required?: boolean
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
  subtotal?: string | null
  commission_bps?: number | null
  commission_amount?: string | null
  restaurant_amount?: string | null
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
  pickup_bypassed_at?: string | null
  pickup_otp_required?: boolean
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
  event_type:
    | 'order.paid'
    | 'order.accepted'
    | 'order.preparing'
    | 'order.ready_for_pickup'
    | 'order.completed'
    | 'order.rejected'
    | 'order.cancelled'
  order_id: string
  order_number: string
  restaurant_id: string
  order_status: OrderStatus
  paid_at?: string | null
  created_at?: string | null
}

export type AdminOverview = {
  restaurants_by_status: Record<string, number>
  customers: {
    total: number
    profile_completed: number
    disabled: number
  }
  orders_by_status: Record<string, number>
  payments_by_status: Record<string, number>
  refunds_by_status: Record<string, number>
  commission_summary: {
    gross_commission: string
    reversed_commission: string
    net_commission: string
  }
  settlement_status: {
    settlement_mode: string
    razorpay_route_configured: boolean
    message: string
  }
  audit_capabilities: {
    supported_sources: string[]
    missing_sources: string[]
  }
}

export type AdminRestaurantSummary = {
  id: string
  name: string
  slug: string
  vendor_type?: VendorType
  vendor_type_verified_at?: string | null
  fssai_mode?: FssaiMode | null
  fssai_status?: FssaiStatus
  fssai_number?: string | null
  fssai_holder_name?: string | null
  fssai_verified_at?: string | null
  description: string | null
  address: string | null
  phone: string | null
  status: RestaurantStatus
  member_count: number
  order_count: number
  available_menu_items: number
  total_menu_items: number
  created_at: string
  updated_at: string
}

export type AdminOrderPaymentSummary = {
  id: string
  status: PaymentStatus
  amount: string
  currency: string
  provider_order_id: string | null
  provider_payment_id: string | null
}

export type AdminOrderRefundSummary = {
  id: string
  status: string
  source: RefundSource
  amount: string
  reason: string
  attempt_count: number
  provider_error_code: string | null
  updated_at: string
  processed_at: string | null
}

export type AdminRefundEligibility = {
  eligible: boolean
  action_type: 'none' | 'initiate' | 'retry'
  reason: string | null
}

export type AdminOrderSummary = {
  id: string
  order_number: string
  restaurant_id: string
  restaurant_name: string
  subtotal: string
  commission_amount: string
  restaurant_amount: string
  total_amount: string
  order_status: OrderStatus
  payment_status: PaymentStatus
  order_location_type: OrderLocationType | null
  reconciliation_reason: string | null
  cancellation_reason: string | null
  paid_at: string | null
  created_at: string
  latest_payment: AdminOrderPaymentSummary | null
  latest_refund: AdminOrderRefundSummary | null
  refund_eligibility: AdminRefundEligibility
}

export type AdminRefundRecord = {
  id: string
  order_id: string
  order_number: string
  restaurant_name: string
  amount: string
  currency: string
  status: string
  source: RefundSource
  reason: string
  provider_status: string | null
  provider_error_code: string | null
  attempt_count: number
  retry_eligible: boolean
  retry_ineligible_reason: string | null
  reconciliation_required: boolean
  created_at: string
  updated_at: string
  processed_at: string | null
}

export type AdminCommissionRecord = {
  id: string
  order_id: string
  order_number: string
  restaurant_name: string
  entry_type: 'commission' | 'commission_reversal'
  amount: string
  description: string | null
  created_at: string
}

export type AdminRefundsAndCommissionsResponse = {
  refunds: AdminRefundRecord[]
  commissions: AdminCommissionRecord[]
  commission_summary: {
    gross_commission: string
    reversed_commission: string
    net_commission: string
  }
  settlement_status: {
    settlement_mode: string
    razorpay_route_configured: boolean
    message: string
  }
}

export type AdminManualRefundResponse = {
  id: string
  order_id: string
  payment_id: string
  amount: string
  currency: string
  status: string
  reason: string
  source: RefundSource
  provider_status: string | null
  created_at: string
  processed_at: string | null
}

export type AdminCustomerSummary = {
  id: string
  full_name: string | null
  email: string | null
  phone_verified: boolean
  profile_completed: boolean
  default_location_type: OrderLocationType | null
  disabled_at: string | null
  order_count: number
  created_at: string
}

export type AdminAuditCategory =
  | 'all'
  | 'admin_action'
  | 'order_status'
  | 'pickup_verification'
  | 'webhook'

export type AdminAuditTargetType = 'restaurant' | 'order' | 'refund'

export type AdminAuditEvent = {
  id: string
  category: Exclude<AdminAuditCategory, 'all'>
  occurred_at: string
  event_name: string
  subject: string
  detail: string
  actor_id: string | null
  actor_label?: string | null
  target_type?: string | null
  target_id?: string | null
  previous_state?: string | null
  new_state?: string | null
  reason?: string | null
  details?: Record<string, unknown> | null
}

export type AdminAuditResponse = {
  events: AdminAuditEvent[]
  total_count?: number | null
  has_more?: boolean
  historical_gap_notice?: string
  supported_sources: string[]
  unsupported_sources: string[]
}

export type VendorLedgerEntryType =
  | 'order_earning'
  | 'refund_adjustment'
  | 'manual_adjustment'

export type VendorLedgerFilter =
  | 'all'
  | 'earnings'
  | 'pending'
  | 'paid'
  | 'adjustments'

export type PayoutBatchStatus =
  | 'draft'
  | 'pending_payment'
  | 'paid'
  | 'failed'
  | 'cancelled'

export type PayoutPaymentMethod = 'upi' | 'bank_transfer'

export type VendorEarningsSummary = {
  restaurant_id: string
  available_to_receive: string
  pending_payout: string
  total_earned: string
  total_paid: string
  total_gross_earned: string
  total_commission_deducted: string
  total_refund_adjustments: string
  total_manual_adjustments: string
  total_adjustments: string
  blocked_amount: string
  carry_forward_deficit: string
  eligible_entry_count: number
  eligible_order_count: number
  last_payout_at: string | null
  reconciliation_discrepancy: string
  reconciliation_ok: boolean
}

export type VendorLedgerTransactionItem = {
  id: string
  entry_type: VendorLedgerEntryType
  reference_label: string
  order_id: string | null
  order_number: string | null
  refund_id: string | null
  payout_batch_id: string | null
  batch_reference: string | null
  gross_amount: string
  commission_amount: string
  net_amount: string
  status: string
  explanation: string
  reason: string | null
  created_at: string
}

export type VendorLedgerHistoryResponse = {
  items: VendorLedgerTransactionItem[]
  total_count: number
  has_more: boolean
}

export type VendorPayoutBatchSummary = {
  id: string
  batch_reference: string
  status: PayoutBatchStatus
  gross_amount: string
  commission_amount: string
  adjustment_amount: string
  total_amount: string
  currency: string
  order_count: number
  entry_count: number
  payment_method: PayoutPaymentMethod | null
  payment_reference: string | null
  paid_at: string | null
  failure_reason: string | null
  created_at: string
}

export type VendorPayoutBatchOrderItem = {
  ledger_entry_id: string
  entry_type: VendorLedgerEntryType
  order_id: string | null
  order_number: string | null
  refund_id: string | null
  gross_amount: string
  commission_amount: string
  net_amount: string
  reason: string | null
  created_at: string
}

export type VendorPayoutBatchDetail = VendorPayoutBatchSummary & {
  items: VendorPayoutBatchOrderItem[]
}

export type AdminVendorPayoutSummary = {
  restaurant_id: string
  restaurant_name: string
  restaurant_slug: string
  restaurant_status: RestaurantStatus
  available_to_receive: string
  pending_payout: string
  total_earned: string
  total_paid: string
  total_refund_adjustments: string
  total_manual_adjustments: string
  blocked_amount: string
  carry_forward_deficit: string
  eligible_order_count: number
  eligible_entry_count: number
  last_payout_at: string | null
  reconciliation_discrepancy: string
  reconciliation_ok: boolean
}

export type AdminPayoutOverview = {
  total_eligible_vendor_balance: string
  total_pending_payouts: string
  total_paid_out: string
  total_refund_adjustments: string
  total_carry_forward_deficit: string
  eligible_vendor_count: number
  reconciliation_discrepancy_count: number
  vendors: AdminVendorPayoutSummary[]
}

export type AdminVendorPreviewEntry = {
  ledger_entry_id: string
  entry_type: VendorLedgerEntryType
  order_id: string | null
  order_number: string | null
  refund_id: string | null
  gross_amount: string
  commission_amount: string
  net_amount: string
  description: string | null
  reason: string | null
  created_at: string
}

export type AdminVendorPreviewResponse = {
  summary: AdminVendorPayoutSummary
  entries: AdminVendorPreviewEntry[]
}

export type AdminPayoutBatchSummary = {
  id: string
  batch_reference: string
  restaurant_id: string
  restaurant_name: string | null
  status: PayoutBatchStatus
  gross_amount: string
  commission_amount: string
  adjustment_amount: string
  total_amount: string
  currency: string
  order_count: number
  entry_count: number
  payment_method: PayoutPaymentMethod | null
  payment_reference: string | null
  paid_at: string | null
  admin_note: string | null
  failure_reason: string | null
  created_by: string
  confirmed_by: string | null
  created_at: string
  updated_at: string
}

export type AdminPayoutAuditLogItem = {
  id: string
  payout_batch_id: string | null
  restaurant_id: string
  actor_id: string
  action: string
  previous_status: string | null
  new_status: string | null
  amount: string | null
  payment_reference: string | null
  reason: string | null
  created_at: string
}

export type AdminPayoutBatchDetail = AdminPayoutBatchSummary & {
  items: AdminVendorPreviewEntry[]
  audit_logs: AdminPayoutAuditLogItem[]
}
