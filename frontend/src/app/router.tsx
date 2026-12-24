import { Suspense, lazy } from 'react'
import { Route, Routes } from 'react-router-dom'
import { ProtectedRoute } from '@/auth/ProtectedRoute'
import { RouteSuspenseFallback } from '@/components/ui/Skeleton'
import { LandingPage } from '@/pages/LandingPage'
import { NotFoundPage } from '@/pages/NotFoundPage'

const AccountPage = lazy(() =>
  import('@/pages/AccountPage').then((module) => ({ default: module.AccountPage })),
)
const AdminAuditPage = lazy(() =>
  import('@/pages/AdminAuditPage').then((module) => ({ default: module.AdminAuditPage })),
)
const AdminCustomersPage = lazy(() =>
  import('@/pages/AdminCustomersPage').then((module) => ({
    default: module.AdminCustomersPage,
  })),
)
const AdminDashboardPage = lazy(() =>
  import('@/pages/AdminDashboardPage').then((module) => ({
    default: module.AdminDashboardPage,
  })),
)
const AdminOrdersPage = lazy(() =>
  import('@/pages/AdminOrdersPage').then((module) => ({
    default: module.AdminOrdersPage,
  })),
)
const AdminPayoutsPage = lazy(() =>
  import('@/pages/AdminPayoutsPage').then((module) => ({
    default: module.AdminPayoutsPage,
  })),
)
const AdminRefundsPage = lazy(() =>
  import('@/pages/AdminRefundsPage').then((module) => ({
    default: module.AdminRefundsPage,
  })),
)
const AdminRestaurantApplicationsPage = lazy(() =>
  import('@/pages/AdminRestaurantApplicationsPage').then((module) => ({
    default: module.AdminRestaurantApplicationsPage,
  })),
)
const AdminRestaurantsPage = lazy(() =>
  import('@/pages/AdminRestaurantsPage').then((module) => ({
    default: module.AdminRestaurantsPage,
  })),
)
const AuthCallbackPage = lazy(() =>
  import('@/pages/AuthCallbackPage').then((module) => ({
    default: module.AuthCallbackPage,
  })),
)
const CartPage = lazy(() =>
  import('@/pages/CartPage').then((module) => ({ default: module.CartPage })),
)
const CompleteProfilePage = lazy(() =>
  import('@/pages/CompleteProfilePage').then((module) => ({
    default: module.CompleteProfilePage,
  })),
)
const CustomerOrdersPage = lazy(() =>
  import('@/pages/CustomerOrdersPage').then((module) => ({
    default: module.CustomerOrdersPage,
  })),
)
const LoginPage = lazy(() =>
  import('@/pages/LoginPage').then((module) => ({ default: module.LoginPage })),
)
const PublicRestaurantPage = lazy(() =>
  import('@/pages/PublicRestaurantPage').then((module) => ({
    default: module.PublicRestaurantPage,
  })),
)
const RestaurantApplicationPage = lazy(() =>
  import('@/pages/RestaurantApplicationPage').then((module) => ({
    default: module.RestaurantApplicationPage,
  })),
)
const RestaurantDashboardPage = lazy(() =>
  import('@/pages/RestaurantDashboardPage').then((module) => ({
    default: module.RestaurantDashboardPage,
  })),
)
const RestaurantEarningsPage = lazy(() =>
  import('@/pages/RestaurantEarningsPage').then((module) => ({
    default: module.RestaurantEarningsPage,
  })),
)
const RestaurantManagementPage = lazy(() =>
  import('@/pages/RestaurantManagementPage').then((module) => ({
    default: module.RestaurantManagementPage,
  })),
)
const RestaurantOrdersPage = lazy(() =>
  import('@/pages/RestaurantOrdersPage').then((module) => ({
    default: module.RestaurantOrdersPage,
  })),
)
const SignupPage = lazy(() =>
  import('@/pages/SignupPage').then((module) => ({ default: module.SignupPage })),
)

export function AppRouter() {
  return (
    <Suspense fallback={<RouteSuspenseFallback />}>
      <Routes>
        <Route path="/" element={<LandingPage />} />
        <Route path="/r/:slug" element={<PublicRestaurantPage />} />
        <Route path="/cart" element={<CartPage />} />
        <Route
          path="/orders"
          element={
            <ProtectedRoute allowedRole="customer" requireCompleteProfile>
              <CustomerOrdersPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/orders/:orderId"
          element={
            <ProtectedRoute allowedRole="customer" requireCompleteProfile>
              <CustomerOrdersPage />
            </ProtectedRoute>
          }
        />
        <Route path="/login" element={<LoginPage />} />
        <Route path="/signup" element={<SignupPage />} />
        <Route path="/auth/callback" element={<AuthCallbackPage />} />
        <Route
          path="/complete-profile"
          element={
            <ProtectedRoute requireCompleteProfile={false}>
              <CompleteProfilePage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/partner/apply"
          element={
            <ProtectedRoute allowedRole="customer" requireCompleteProfile>
              <RestaurantApplicationPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/restaurants/apply"
          element={
            <ProtectedRoute allowedRole="customer" requireCompleteProfile>
              <RestaurantApplicationPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/restaurants"
          element={
            <ProtectedRoute allowedRole="customer">
              <RestaurantDashboardPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/restaurants/:restaurantId"
          element={
            <ProtectedRoute allowedRole="customer" requireRestaurantAccess>
              <RestaurantManagementPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/restaurants/:restaurantId/orders"
          element={
            <ProtectedRoute allowedRole="customer" requireRestaurantAccess>
              <RestaurantOrdersPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/restaurants/:restaurantId/earnings"
          element={
            <ProtectedRoute allowedRole="customer" requireRestaurantAccess>
              <RestaurantEarningsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/admin"
          element={
            <ProtectedRoute allowedRole="admin">
              <AdminDashboardPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/admin/restaurant-applications"
          element={
            <ProtectedRoute allowedRole="admin">
              <AdminRestaurantApplicationsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/admin/restaurants"
          element={
            <ProtectedRoute allowedRole="admin">
              <AdminRestaurantsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/admin/orders"
          element={
            <ProtectedRoute allowedRole="admin">
              <AdminOrdersPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/admin/payouts"
          element={
            <ProtectedRoute allowedRole="admin">
              <AdminPayoutsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/admin/refunds"
          element={
            <ProtectedRoute allowedRole="admin">
              <AdminRefundsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/admin/customers"
          element={
            <ProtectedRoute allowedRole="admin">
              <AdminCustomersPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/admin/audit"
          element={
            <ProtectedRoute allowedRole="admin">
              <AdminAuditPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/app"
          element={
            <ProtectedRoute requireCompleteProfile>
              <AccountPage />
            </ProtectedRoute>
          }
        />
        <Route path="*" element={<NotFoundPage />} />
      </Routes>
    </Suspense>
  )
}
