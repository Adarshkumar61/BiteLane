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
