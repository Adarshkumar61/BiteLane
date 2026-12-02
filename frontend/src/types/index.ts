export type UserRole = 'customer' | 'admin'
export type RestaurantMemberRole = 'owner' | 'manager' | 'staff'
export type RestaurantStatus = 'pending' | 'approved' | 'rejected' | 'suspended'

export type Profile = {
  id: string
  full_name: string | null
  phone: string | null
  role: UserRole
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
