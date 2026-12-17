const HIDDEN_PATH_PREFIXES = [
  '/cart',
  '/login',
  '/signup',
  '/auth/',
  '/complete-profile',
  '/admin',
  '/restaurants',
]

export function shouldShowStickyCartBar(pathname: string, itemCount: number): boolean {
  if (itemCount <= 0) {
    return false
  }
  return !HIDDEN_PATH_PREFIXES.some(
    (prefix) => pathname === prefix || pathname.startsWith(prefix),
  )
}
