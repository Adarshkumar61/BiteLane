import { Route, Routes } from 'react-router-dom'
import { ProtectedRoute } from '@/auth/ProtectedRoute'
import { AccountPage } from '@/pages/AccountPage'
import { AdminRestaurantApplicationsPage } from '@/pages/AdminRestaurantApplicationsPage'
import { AuthCallbackPage } from '@/pages/AuthCallbackPage'
import { CartPage } from '@/pages/CartPage'
import { CompleteProfilePage } from '@/pages/CompleteProfilePage'
import { CustomerOrdersPage } from '@/pages/CustomerOrdersPage'
import { LandingPage } from '@/pages/LandingPage'
import { LoginPage } from '@/pages/LoginPage'
import { NotFoundPage } from '@/pages/NotFoundPage'
import { RestaurantApplicationPage } from '@/pages/RestaurantApplicationPage'
import { RestaurantDashboardPage } from '@/pages/RestaurantDashboardPage'
import { RestaurantManagementPage } from '@/pages/RestaurantManagementPage'
import { RestaurantOrdersPage } from '@/pages/RestaurantOrdersPage'
import { PublicRestaurantPage } from '@/pages/PublicRestaurantPage'
import { SignupPage } from '@/pages/SignupPage'

export function AppRouter() {
  return (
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
          <ProtectedRoute>
            <RestaurantDashboardPage />
          </ProtectedRoute>
        }
      />
      <Route
        path="/restaurants/:restaurantId"
        element={
          <ProtectedRoute>
            <RestaurantManagementPage />
          </ProtectedRoute>
        }
      />
      <Route
        path="/restaurants/:restaurantId/orders"
        element={
          <ProtectedRoute>
            <RestaurantOrdersPage />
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
        path="/app"
        element={
          <ProtectedRoute requireCompleteProfile>
            <AccountPage />
          </ProtectedRoute>
        }
      />
      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  )
}
