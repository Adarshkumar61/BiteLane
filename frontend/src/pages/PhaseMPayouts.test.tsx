import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@supabase/supabase-js'
import { AuthContext, type AuthContextValue } from '@/auth/AuthContext'
import { AdminPayoutsPage } from '@/pages/AdminPayoutsPage'
import { RestaurantEarningsPage } from '@/pages/RestaurantEarningsPage'
import {
  cancelAdminPayoutBatch,
  confirmAdminPayoutBatchPayment,
  createAdminPayoutBatch,
  fetchAdminPayoutAuditLogs,
  fetchAdminPayoutBatches,
  fetchAdminPayoutOverview,
  fetchAdminVendorPayoutPreview,
  fetchCurrentProfile,
  fetchMyRestaurants,
  fetchVendorEarningsLedger,
  fetchVendorEarningsSummary,
  fetchVendorPayoutDetail,
  fetchVendorPayouts,
} from '@/lib/api'

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    cancelAdminPayoutBatch: vi.fn(),
    confirmAdminPayoutBatchPayment: vi.fn(),
    createAdminPayoutBatch: vi.fn(),
    fetchAdminPayoutAuditLogs: vi.fn(),
    fetchAdminPayoutBatches: vi.fn(),
    fetchAdminPayoutOverview: vi.fn(),
    fetchAdminVendorPayoutPreview: vi.fn(),
    fetchCurrentProfile: vi.fn(),
    fetchMyRestaurants: vi.fn(),
    fetchVendorEarningsLedger: vi.fn(),
    fetchVendorEarningsSummary: vi.fn(),
    fetchVendorPayoutDetail: vi.fn(),
    fetchVendorPayouts: vi.fn(),
  }
})

const testSession: Session = {
  access_token: 'tok',
  refresh_token: 'ref',
  expires_in: 3600,
  token_type: 'bearer',
  user: {
    id: 'user-1',
    aud: 'authenticated',
    role: 'authenticated',
    app_metadata: {},
    user_metadata: {},
    created_at: '2026-12-01T00:00:00.000Z',
  },
}

function renderWithRoute(initialRoute: string, element: React.ReactNode, routePath: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const auth: AuthContextValue = {
    session: testSession,
    loading: false,
    isConfigured: true,
    initializationError: null,
    signInWithGoogle: vi.fn(),
    signOut: vi.fn(),
  }
  return render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={auth}>
        <MemoryRouter initialEntries={[initialRoute]}>
          <Routes>
            <Route path={routePath} element={element} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

describe('Phase M Vendor Earnings & Admin Payouts', () => {
  beforeEach(() => {
    vi.mocked(fetchCurrentProfile).mockResolvedValue({
      id: 'user-1',
      full_name: 'Owner User',
      email: 'owner@campus.edu',
      phone: '+919876543210',
      phone_verified: false,
      verified_phone: null,
      phone_verified_at: null,
      role: 'customer',
      has_restaurant_access: true,
      default_location_type: 'campus',
      default_location: 'University Main Gate',
      profile_completed_at: '2026-12-01T00:00:00.000Z',
      profile_completed: true,
    })
  })

  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('renders Vendor Earnings summaries, filter tabs, pagination, and payout batch details', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchMyRestaurants).mockResolvedValue([
      { id: 'rest-1', name: 'Campus Cafe', status: 'approved', role: 'owner' },
    ])
    vi.mocked(fetchVendorEarningsSummary).mockResolvedValue({
      restaurant_id: 'rest-1',
      available_to_receive: '475.00',
      pending_payout: '190.00',
      total_earned: '950.00',
      total_paid: '285.00',
      total_gross_earned: '1000.00',
      total_commission_deducted: '50.00',
      total_refund_adjustments: '0.00',
      total_manual_adjustments: '0.00',
      total_adjustments: '0.00',
      blocked_amount: '0.00',
      carry_forward_deficit: '0.00',
      eligible_entry_count: 1,
      eligible_order_count: 1,
      last_payout_at: '2026-12-20T10:00:00Z',
      reconciliation_discrepancy: '0.00',
      reconciliation_ok: true,
    })
    vi.mocked(fetchVendorEarningsLedger).mockResolvedValue({
      items: [
        {
          id: 'le-1',
          entry_type: 'order_earning',
          reference_label: 'Order #BL-1024',
          order_id: 'ord-1',
          order_number: 'BL-1024',
          refund_id: null,
          payout_batch_id: null,
          batch_reference: null,
          gross_amount: '500.00',
          commission_amount: '25.00',
          net_amount: '475.00',
          status: 'available',
          explanation: 'Completed order earning (after 5% platform fee)',
          reason: null,
          created_at: '2026-12-23T09:00:00Z',
        },
      ],
      total_count: 2,
      has_more: true,
    })
    vi.mocked(fetchVendorPayouts).mockResolvedValue([
      {
        id: 'batch-1',
        batch_reference: 'BLPAY-20261220-AB12',
        status: 'paid',
        gross_amount: '300.00',
        commission_amount: '15.00',
        adjustment_amount: '0.00',
        total_amount: '285.00',
        currency: 'INR',
        order_count: 1,
        entry_count: 1,
        payment_method: 'upi',
        payment_reference: 'UTR987654321',
        paid_at: '2026-12-20T10:00:00Z',
        failure_reason: null,
        created_at: '2026-12-20T09:00:00Z',
      },
    ])
    vi.mocked(fetchVendorPayoutDetail).mockResolvedValue({
      id: 'batch-1',
      batch_reference: 'BLPAY-20261220-AB12',
      status: 'paid',
      gross_amount: '300.00',
      commission_amount: '15.00',
      adjustment_amount: '0.00',
      total_amount: '285.00',
      currency: 'INR',
      order_count: 1,
      entry_count: 1,
      payment_method: 'upi',
      payment_reference: 'UTR987654321',
      paid_at: '2026-12-20T10:00:00Z',
      failure_reason: null,
      created_at: '2026-12-20T09:00:00Z',
      items: [
        {
          ledger_entry_id: 'le-old',
          entry_type: 'order_earning',
          order_id: 'ord-old',
          order_number: 'BL-900',
          refund_id: null,
          gross_amount: '300.00',
          commission_amount: '15.00',
          net_amount: '285.00',
          reason: null,
          created_at: '2026-12-19T09:00:00Z',
        },
      ],
    })

    renderWithRoute(
      '/restaurants/rest-1/earnings',
      <RestaurantEarningsPage />,
      '/restaurants/:restaurantId/earnings',
    )

    expect(await screen.findByText('₹475.00')).toBeInTheDocument()
    expect(screen.getByText('₹190.00')).toBeInTheDocument()
    expect(screen.getByText('₹950.00')).toBeInTheDocument()
    expect(screen.getAllByText('₹285.00').length).toBeGreaterThanOrEqual(1)
    expect(screen.getByText('Order #BL-1024')).toBeInTheDocument()

    await user.click(screen.getByRole('tab', { name: 'Refunds & adjustments' }))
    await waitFor(() => {
      expect(fetchVendorEarningsLedger).toHaveBeenCalledWith(
        'rest-1',
        expect.objectContaining({ filter: 'adjustments' }),
      )
    })

    await user.click(screen.getByRole('button', { name: 'View payout details' }))
    expect(await screen.findByText('Order #BL-900')).toBeInTheDocument()
    expect(screen.getByText('UTR987654321')).toBeInTheDocument()
  })

  it('blocks staff from viewing RestaurantEarningsPage', async () => {
    vi.mocked(fetchMyRestaurants).mockResolvedValue([
      { id: 'rest-1', name: 'Campus Cafe', status: 'approved', role: 'staff' },
    ])
    renderWithRoute(
      '/restaurants/rest-1/earnings',
      <RestaurantEarningsPage />,
      '/restaurants/:restaurantId/earnings',
    )
    expect(await screen.findByText('Earnings access restricted')).toBeInTheDocument()
    expect(fetchVendorEarningsSummary).not.toHaveBeenCalled()
  })

  it('supports Admin Payouts preview, batch creation, manual payment confirmation, and cancellation', async () => {
    const user = userEvent.setup()
    vi.mocked(fetchCurrentProfile).mockResolvedValue({
      id: 'user-1',
      full_name: 'Admin User',
      email: 'admin@campus.edu',
      phone: null,
      phone_verified: false,
      verified_phone: null,
      phone_verified_at: null,
      role: 'admin',
      has_restaurant_access: false,
      default_location_type: null,
      default_location: null,
      profile_completed_at: '2026-12-01T00:00:00.000Z',
      profile_completed: true,
    })
    vi.mocked(fetchAdminPayoutOverview).mockResolvedValue({
      total_eligible_vendor_balance: '475.00',
      total_pending_payouts: '0.00',
      total_paid_out: '0.00',
      total_refund_adjustments: '0.00',
      total_carry_forward_deficit: '0.00',
      eligible_vendor_count: 1,
      reconciliation_discrepancy_count: 0,
      vendors: [
        {
          restaurant_id: 'rest-1',
          restaurant_name: 'Campus Cafe',
          restaurant_slug: 'campus-cafe',
          restaurant_status: 'approved',
          available_to_receive: '475.00',
          pending_payout: '0.00',
          total_earned: '475.00',
          total_paid: '0.00',
          total_refund_adjustments: '0.00',
          total_manual_adjustments: '0.00',
          blocked_amount: '0.00',
          carry_forward_deficit: '0.00',
          eligible_order_count: 1,
          eligible_entry_count: 1,
          last_payout_at: null,
          reconciliation_discrepancy: '0.00',
          reconciliation_ok: true,
        },
      ],
    })
    vi.mocked(fetchAdminVendorPayoutPreview).mockResolvedValue({
      summary: {
        restaurant_id: 'rest-1',
        restaurant_name: 'Campus Cafe',
        restaurant_slug: 'campus-cafe',
        restaurant_status: 'approved',
        available_to_receive: '475.00',
        pending_payout: '0.00',
        total_earned: '475.00',
        total_paid: '0.00',
        total_refund_adjustments: '0.00',
        total_manual_adjustments: '0.00',
        blocked_amount: '0.00',
        carry_forward_deficit: '0.00',
        eligible_order_count: 1,
        eligible_entry_count: 1,
        last_payout_at: null,
        reconciliation_discrepancy: '0.00',
        reconciliation_ok: true,
      },
      entries: [
        {
          ledger_entry_id: 'le-1',
          entry_type: 'order_earning',
          order_id: 'ord-1',
          order_number: 'BL-1024',
          refund_id: null,
          gross_amount: '500.00',
          commission_amount: '25.00',
          net_amount: '475.00',
          description: 'Completed order',
          reason: null,
          created_at: '2026-12-23T09:00:00Z',
        },
      ],
    })
    vi.mocked(fetchAdminPayoutBatches).mockResolvedValue([
      {
        id: 'batch-1',
        batch_reference: 'BLPAY-20261223-XYZ1',
        restaurant_id: 'rest-1',
        restaurant_name: 'Campus Cafe',
        status: 'pending_payment',
        gross_amount: '500.00',
        commission_amount: '25.00',
        adjustment_amount: '0.00',
        total_amount: '475.00',
        currency: 'INR',
        order_count: 1,
        entry_count: 1,
        payment_method: null,
        payment_reference: null,
        paid_at: null,
        admin_note: null,
        failure_reason: null,
        created_by: 'user-1',
        confirmed_by: null,
        created_at: '2026-12-23T09:10:00Z',
        updated_at: '2026-12-23T09:10:00Z',
      },
    ])
    vi.mocked(fetchAdminPayoutAuditLogs).mockResolvedValue([])
    vi.mocked(createAdminPayoutBatch).mockResolvedValue({
      id: 'batch-1',
      batch_reference: 'BLPAY-20261223-XYZ1',
      restaurant_id: 'rest-1',
      restaurant_name: 'Campus Cafe',
      status: 'pending_payment',
      gross_amount: '500.00',
      commission_amount: '25.00',
      adjustment_amount: '0.00',
      total_amount: '475.00',
      currency: 'INR',
      order_count: 1,
      entry_count: 1,
      payment_method: null,
      payment_reference: null,
      paid_at: null,
      admin_note: null,
      failure_reason: null,
      created_by: 'user-1',
      confirmed_by: null,
      created_at: '2026-12-23T09:10:00Z',
      updated_at: '2026-12-23T09:10:00Z',
      items: [],
      audit_logs: [],
    })
    vi.mocked(confirmAdminPayoutBatchPayment).mockResolvedValue({
      id: 'batch-1',
      batch_reference: 'BLPAY-20261223-XYZ1',
      restaurant_id: 'rest-1',
      restaurant_name: 'Campus Cafe',
      status: 'paid',
      gross_amount: '500.00',
      commission_amount: '25.00',
      adjustment_amount: '0.00',
      total_amount: '475.00',
      currency: 'INR',
      order_count: 1,
      entry_count: 1,
      payment_method: 'upi',
      payment_reference: 'UTR555666777',
      paid_at: '2026-12-23T12:00:00Z',
      admin_note: 'Paid via UPI',
      failure_reason: null,
      created_by: 'user-1',
      confirmed_by: 'user-1',
      created_at: '2026-12-23T09:10:00Z',
      updated_at: '2026-12-23T12:00:00Z',
      items: [],
      audit_logs: [],
    })

    renderWithRoute('/admin/payouts', <AdminPayoutsPage />, '/admin/payouts')

    expect(await screen.findByText('Campus Cafe')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Review & create batch' }))
    expect(await screen.findByText('Order #BL-1024')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Create payout batch' }))
    expect(await screen.findByRole('status')).toHaveTextContent('BLPAY-20261223-XYZ1')

    await user.click(screen.getByRole('button', { name: 'Confirm payment' }))
    await user.type(screen.getByLabelText('UTR / RRN / Bank reference'), 'UTR555666777')
    await user.click(screen.getByRole('button', { name: 'Mark as Paid' }))

    await waitFor(() => {
      expect(confirmAdminPayoutBatchPayment).toHaveBeenCalledWith(
        'batch-1',
        expect.objectContaining({
          payment_method: 'upi',
          payment_reference: 'UTR555666777',
        }),
      )
    })

    vi.mocked(cancelAdminPayoutBatch).mockResolvedValue({
      id: 'batch-1',
      batch_reference: 'BLPAY-20261223-XYZ1',
      restaurant_id: 'rest-1',
      restaurant_name: 'Campus Cafe',
      status: 'cancelled',
      gross_amount: '500.00',
      commission_amount: '25.00',
      adjustment_amount: '0.00',
      total_amount: '475.00',
      currency: 'INR',
      order_count: 1,
      entry_count: 1,
      payment_method: null,
      payment_reference: null,
      paid_at: null,
      admin_note: null,
      failure_reason: 'Wrong UPI handle',
      created_by: 'user-1',
      confirmed_by: null,
      created_at: '2026-12-23T09:10:00Z',
      updated_at: '2026-12-23T12:05:00Z',
      items: [],
      audit_logs: [],
    })
    await user.click(screen.getByRole('button', { name: 'Cancel batch' }))
    await user.type(screen.getByLabelText('Audit reason'), 'Wrong UPI handle')
    await user.click(screen.getByRole('button', { name: 'Confirm' }))
    await waitFor(() => {
      expect(cancelAdminPayoutBatch).toHaveBeenCalledWith('batch-1', 'Wrong UPI handle')
    })
  })

  it('surfaces vendor payout history load failure with retry and shows empty state only on success', async () => {
    const user = userEvent.setup()

    vi.mocked(fetchMyRestaurants).mockResolvedValue([
      { id: 'rest-1', name: 'Campus Cafe', status: 'approved', role: 'owner' },
    ])
    vi.mocked(fetchVendorEarningsSummary).mockResolvedValue({
      restaurant_id: 'rest-1',
      available_to_receive: '0.00',
      pending_payout: '0.00',
      total_earned: '0.00',
      total_paid: '0.00',
      total_gross_earned: '0.00',
      total_commission_deducted: '0.00',
      total_refund_adjustments: '0.00',
      total_manual_adjustments: '0.00',
      total_adjustments: '0.00',
      blocked_amount: '0.00',
      carry_forward_deficit: '0.00',
      eligible_entry_count: 0,
      eligible_order_count: 0,
      last_payout_at: null,
      reconciliation_discrepancy: '0.00',
      reconciliation_ok: true,
    })
    vi.mocked(fetchVendorEarningsLedger).mockResolvedValue({
      items: [],
      total_count: 0,
      has_more: false,
    })
    vi.mocked(fetchVendorPayouts)
      .mockRejectedValueOnce(new Error('Network timeout loading payouts'))
      .mockResolvedValueOnce([])

    renderWithRoute(
      '/restaurants/rest-1/earnings',
      <RestaurantEarningsPage />,
      '/restaurants/:restaurantId/earnings',
    )

    expect(await screen.findByText(/Network timeout loading payouts/i)).toBeInTheDocument()
    expect(screen.queryByText(/No payout batches have been created yet\./i)).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Retry payouts' }))

    expect(await screen.findByText(/No payout batches have been created yet\./i)).toBeInTheDocument()
  })

  it('reuses stable idempotency key across create-batch retries and rotates key when starting a new attempt', async () => {
    const user = userEvent.setup()

    vi.mocked(fetchCurrentProfile).mockResolvedValue({
      id: 'user-1',
      full_name: 'Admin User',
      email: 'admin@bitelane.app',
      phone: null,
      phone_verified: false,
      verified_phone: null,
      phone_verified_at: null,
      role: 'admin',
      has_restaurant_access: false,
      default_location_type: null,
      default_location: null,
      profile_completed_at: '2026-12-01T00:00:00.000Z',
      profile_completed: true,
    })
    vi.mocked(fetchAdminPayoutOverview).mockResolvedValue({
      total_eligible_vendor_balance: '475.00',
      total_pending_payouts: '0.00',
      total_paid_out: '0.00',
      total_refund_adjustments: '0.00',
      total_carry_forward_deficit: '0.00',
      eligible_vendor_count: 1,
      reconciliation_discrepancy_count: 0,
      vendors: [
        {
          restaurant_id: 'rest-1',
          restaurant_name: 'Campus Cafe',
          restaurant_slug: 'campus-cafe',
          restaurant_status: 'approved',
          available_to_receive: '475.00',
          pending_payout: '0.00',
          total_earned: '475.00',
          total_paid: '0.00',
          total_refund_adjustments: '0.00',
          total_manual_adjustments: '0.00',
          blocked_amount: '0.00',
          carry_forward_deficit: '0.00',
          eligible_order_count: 1,
          eligible_entry_count: 1,
          last_payout_at: null,
          reconciliation_discrepancy: '0.00',
          reconciliation_ok: true,
        },
      ],
    })
    vi.mocked(fetchAdminVendorPayoutPreview).mockResolvedValue({
      summary: {
        restaurant_id: 'rest-1',
        restaurant_name: 'Campus Cafe',
        restaurant_slug: 'campus-cafe',
        restaurant_status: 'approved',
        available_to_receive: '475.00',
        pending_payout: '0.00',
        total_earned: '475.00',
        total_paid: '0.00',
        total_refund_adjustments: '0.00',
        total_manual_adjustments: '0.00',
        blocked_amount: '0.00',
        carry_forward_deficit: '0.00',
        eligible_order_count: 1,
        eligible_entry_count: 1,
        last_payout_at: null,
        reconciliation_discrepancy: '0.00',
        reconciliation_ok: true,
      },
      entries: [
        {
          ledger_entry_id: 'le-1',
          entry_type: 'order_earning',
          order_id: 'ord-1',
          order_number: 'BL-1024',
          refund_id: null,
          gross_amount: '500.00',
          commission_amount: '25.00',
          net_amount: '475.00',
          description: 'Completed order',
          reason: null,
          created_at: '2026-12-23T09:00:00Z',
        },
      ],
    })
    vi.mocked(fetchAdminPayoutBatches).mockResolvedValue([])
    vi.mocked(fetchAdminPayoutAuditLogs).mockResolvedValue([])

    const batchResult = {
      id: 'batch-1',
      batch_reference: 'BLPAY-20261223-RETRY1',
      restaurant_id: 'rest-1',
      restaurant_name: 'Campus Cafe',
      status: 'pending_payment' as const,
      gross_amount: '500.00',
      commission_amount: '25.00',
      adjustment_amount: '0.00',
      total_amount: '475.00',
      currency: 'INR',
      order_count: 1,
      entry_count: 1,
      payment_method: null,
      payment_reference: null,
      paid_at: null,
      admin_note: null,
      failure_reason: null,
      created_by: 'user-1',
      confirmed_by: null,
      created_at: '2026-12-23T09:10:00Z',
      updated_at: '2026-12-23T09:10:00Z',
      items: [],
      audit_logs: [],
    }
    vi.mocked(createAdminPayoutBatch)
      .mockRejectedValueOnce(new Error('504 Gateway Timeout'))
      .mockResolvedValueOnce(batchResult)
      .mockResolvedValueOnce({ ...batchResult, id: 'batch-2', batch_reference: 'BLPAY-20261223-NEW2' })

    renderWithRoute('/admin/payouts', <AdminPayoutsPage />, '/admin/payouts')

    expect(await screen.findByText('Campus Cafe')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Review & create batch' }))
    expect(await screen.findByText('Order #BL-1024')).toBeInTheDocument()

    // First click fails with timeout.
    await user.click(screen.getByRole('button', { name: 'Create payout batch' }))
    expect(await screen.findByText('504 Gateway Timeout')).toBeInTheDocument()

    // Retry for the same logical attempt sends the exact same Idempotency-Key.
    await user.click(screen.getByRole('button', { name: 'Create payout batch' }))
    expect(await screen.findByRole('status')).toHaveTextContent('BLPAY-20261223-RETRY1')

    const firstKey = vi.mocked(createAdminPayoutBatch).mock.calls[0]?.[1]
    const retryKey = vi.mocked(createAdminPayoutBatch).mock.calls[1]?.[1]
    expect(firstKey).toBeTruthy()
    expect(retryKey).toBe(firstKey)

    // Opening a brand-new preview generates a fresh Idempotency-Key.
    await user.click(screen.getByRole('button', { name: 'Review & create batch' }))
    expect(await screen.findByText('Order #BL-1024')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Create payout batch' }))
    expect(await screen.findByRole('status')).toHaveTextContent('BLPAY-20261223-NEW2')

    const newAttemptKey = vi.mocked(createAdminPayoutBatch).mock.calls[2]?.[1]
    expect(newAttemptKey).toBeTruthy()
    expect(newAttemptKey).not.toBe(firstKey)
  })

  it('formats negative refund adjustment amounts without crashing RestaurantEarningsPage', async () => {
    vi.mocked(fetchMyRestaurants).mockResolvedValue([
      { id: 'rest-1', name: 'Campus Cafe', status: 'approved', role: 'owner' },
    ])
    vi.mocked(fetchVendorEarningsSummary).mockResolvedValue({
      restaurant_id: 'rest-1',
      available_to_receive: '380.00',
      pending_payout: '0.00',
      total_earned: '380.00',
      total_paid: '0.00',
      total_gross_earned: '500.00',
      total_commission_deducted: '25.00',
      total_refund_adjustments: '-95.00',
      total_manual_adjustments: '0.00',
      total_adjustments: '-95.00',
      blocked_amount: '0.00',
      carry_forward_deficit: '0.00',
      eligible_entry_count: 2,
      eligible_order_count: 1,
      last_payout_at: null,
      reconciliation_discrepancy: '0.00',
      reconciliation_ok: true,
    })
    vi.mocked(fetchVendorEarningsLedger).mockResolvedValue({
      items: [
        {
          id: 'le-neg',
          entry_type: 'refund_adjustment',
          reference_label: 'Refund #RF-102',
          order_id: 'ord-2',
          order_number: 'BL-1022',
          refund_id: 'ref-1',
          payout_batch_id: null,
          batch_reference: null,
          gross_amount: '-100.00',
          commission_amount: '-5.00',
          net_amount: '-95.00',
          status: 'available',
          explanation: 'Post-payout refund reversal',
          reason: 'Customer cancelled',
          created_at: '2026-12-23T11:00:00Z',
        },
      ],
      total_count: 1,
      has_more: false,
    })
    vi.mocked(fetchVendorPayouts).mockResolvedValue([])

    renderWithRoute(
      '/restaurants/rest-1/earnings',
      <RestaurantEarningsPage />,
      '/restaurants/:restaurantId/earnings',
    )

    expect((await screen.findAllByText('₹380.00')).length).toBeGreaterThanOrEqual(1)
    expect(screen.getByText('-₹95.00')).toBeInTheDocument()
  })
})
