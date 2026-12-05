import { cn } from '@/lib/cn'

type SkeletonProps = {
  className?: string
}

export function Skeleton({ className }: SkeletonProps) {
  return (
    <div
      aria-hidden="true"
      className={cn(
        'animate-pulse motion-reduce:animate-none rounded-xl bg-ink/10',
        className,
      )}
    />
  )
}

type OrdersDashboardSkeletonProps = {
  label: string
  showCodePlaceholder?: boolean
}

export function OrdersDashboardSkeleton({
  label,
  showCodePlaceholder = false,
}: OrdersDashboardSkeletonProps) {
  return (
    <div
      className="mt-8 grid gap-6 lg:grid-cols-[0.9fr_1.1fr] lg:items-start"
      role="status"
      aria-busy="true"
    >
      <span className="sr-only">{label}</span>
      <div className="space-y-3" aria-hidden="true">
        {[0, 1, 2].map((index) => (
          <div
            key={index}
            className="rounded-2xl border border-line bg-card p-4"
          >
            <div className="flex items-center justify-between gap-2">
              <Skeleton className="h-5 w-28" />
              <Skeleton className="h-5 w-24 rounded-full" />
            </div>
            <Skeleton className="mt-3 h-4 w-44" />
            <Skeleton className="mt-2 h-3 w-32" />
          </div>
        ))}
      </div>

      <div
        className="rounded-2xl border border-line bg-card p-6"
        aria-hidden="true"
      >
        <div className="flex items-start justify-between gap-3 border-b border-line pb-4">
          <div className="space-y-2">
            <Skeleton className="h-3 w-24" />
            <Skeleton className="h-7 w-40" />
          </div>
          <Skeleton className="h-6 w-28 rounded-full" />
        </div>

        {showCodePlaceholder ? (
          <div className="mt-5 rounded-2xl border border-line bg-paper p-5">
            <Skeleton className="h-4 w-32" />
            <Skeleton className="mt-3 h-10 w-36" />
            <Skeleton className="mt-2 h-4 w-64" />
          </div>
        ) : null}

        <div className="mt-5 rounded-xl border border-line bg-paper p-4">
          <div className="flex items-center justify-between gap-2">
            <Skeleton className="h-4 w-24" />
            <Skeleton className="h-4 w-28" />
          </div>
          <Skeleton className="mt-3 h-4 w-56" />
        </div>

        <div className="mt-5 space-y-2">
          <Skeleton className="h-4 w-20" />
          <div className="rounded-xl border border-line bg-paper p-4 space-y-3">
            <Skeleton className="h-4 w-full" />
            <Skeleton className="h-4 w-5/6" />
          </div>
        </div>
      </div>
    </div>
  )
}

export function PickupCodeSkeleton() {
  return (
    <div className="mt-3 space-y-2" role="status" aria-busy="true">
      <span className="sr-only">Retrieving your active pickup code…</span>
      <Skeleton className="h-10 w-36" />
      <Skeleton className="h-4 w-64" />
    </div>
  )
}

export function RestaurantListSkeleton({ label }: { label: string }) {
  return (
    <ul className="mt-8 space-y-4" role="status" aria-busy="true">
      <span className="sr-only">{label}</span>
      {[0, 1].map((index) => (
        <li
          key={index}
          aria-hidden="true"
          className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-line bg-card p-6"
        >
          <div className="space-y-2">
            <Skeleton className="h-6 w-48" />
            <Skeleton className="h-4 w-36" />
          </div>
          <div className="flex gap-3">
            <Skeleton className="h-10 w-32 rounded-full" />
            <Skeleton className="h-10 w-36 rounded-full" />
          </div>
        </li>
      ))}
    </ul>
  )
}
