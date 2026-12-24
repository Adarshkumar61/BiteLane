import type { PublicRestaurant, RestaurantProfile } from '@/types'

const WEEKDAY_LABELS: Record<string, string> = {
  mon: 'Mon',
  tue: 'Tue',
  wed: 'Wed',
  thu: 'Thu',
  fri: 'Fri',
  sat: 'Sat',
  sun: 'Sun',
}

type ScheduleLike = Pick<
  PublicRestaurant | RestaurantProfile,
  'is_closed' | 'opening_time' | 'closing_time' | 'closed_days' | 'timezone' | 'is_open_now' | 'next_open_at'
>

export function formatTime12Hour(hhmm: string): string {
  const [hourStr, minuteStr] = hhmm.split(':')
  const hourNum = Number.parseInt(hourStr ?? '', 10)
  const minuteNum = Number.parseInt(minuteStr ?? '0', 10)
  if (!Number.isFinite(hourNum) || !Number.isFinite(minuteNum)) {
    return hhmm
  }
  const suffix = hourNum >= 12 ? 'PM' : 'AM'
  const hour12 = hourNum % 12 === 0 ? 12 : hourNum % 12
  return `${hour12}:${String(minuteNum).padStart(2, '0')} ${suffix}`
}

export function formatNextOpenLabel(schedule: ScheduleLike): string | null {
  if (!schedule.next_open_at) {
    return null
  }
  const parsed = new Date(schedule.next_open_at)
  if (Number.isNaN(parsed.getTime())) {
    return null
  }
  try {
    return new Intl.DateTimeFormat('en-IN', {
      timeZone: schedule.timezone || 'Asia/Kolkata',
      weekday: 'short',
      hour: 'numeric',
      minute: '2-digit',
    }).format(parsed)
  } catch {
    return parsed.toLocaleString()
  }
}

export function formatHoursWindow(schedule: ScheduleLike): string | null {
  if (!schedule.opening_time || !schedule.closing_time) {
    return null
  }
  return `${formatTime12Hour(schedule.opening_time)} – ${formatTime12Hour(schedule.closing_time)}`
}

export function formatClosedDaysSummary(closedDays?: string[]): string | null {
  if (!closedDays || closedDays.length === 0) {
    return null
  }
  return closedDays.map((day) => WEEKDAY_LABELS[day] ?? day).join(', ')
}

export function getVendorAvailabilityLabel(schedule: ScheduleLike): {
  isOpen: boolean
  badgeText: string
  detailText: string | null
} {
  const isOpen = schedule.is_open_now !== false
  if (isOpen) {
    const windowText = formatHoursWindow(schedule)
    return {
      isOpen: true,
      badgeText: 'Open now',
      detailText: windowText ? `Hours today: ${windowText}` : 'Accepting pickup orders',
    }
  }
  if (schedule.is_closed) {
    return {
      isOpen: false,
      badgeText: 'Closed',
      detailText: 'Temporarily closed by vendor',
    }
  }
  const nextLabel = formatNextOpenLabel(schedule)
  return {
    isOpen: false,
    badgeText: 'Closed',
    detailText: nextLabel ? `Opens ${nextLabel}` : 'Currently closed',
  }
}
