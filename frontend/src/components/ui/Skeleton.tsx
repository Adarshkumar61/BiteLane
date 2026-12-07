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

export function RestaurantCardGridSkeleton({ label = 'Loading restaurants…' }: { label?: string }) {
  return (
    <div
      className="mt-8 grid grid-cols-1 gap-6 md:grid-cols-2 lg:grid-cols-3"
      role="status"
      aria-busy="true"
    >
      <span className="sr-only">{label}</span>
      {[0, 1, 2].map((index) => (
        <div
          key={index}
          aria-hidden="true"
          className="flex flex-col rounded-2xl border border-line bg-card p-6"
        >
          <div className="flex items-start gap-4">
            <Skeleton className="h-14 w-14 shrink-0 rounded-2xl" />
            <div className="min-w-0 flex-1 space-y-2">
              <Skeleton className="h-6 w-3/4" />
              <Skeleton className="h-4 w-full" />
            </div>
          </div>
          <Skeleton className="mt-4 h-4 w-5/6" />
          <div className="mt-auto pt-5">
            <Skeleton className="h-4 w-28" />
          </div>
        </div>
      ))}
    </div>
  )
}

export function PublicMenuSkeleton({ label = 'Loading restaurant menu…' }: { label?: string }) {
  return (
    <div className="space-y-8" role="status" aria-busy="true">
      <span className="sr-only">{label}</span>
      <div className="flex items-start gap-4 border-b border-line pb-8" aria-hidden="true">
        <Skeleton className="h-16 w-16 shrink-0 rounded-2xl" />
        <div className="min-w-0 flex-1 space-y-3">
          <Skeleton className="h-9 w-64 max-w-full" />
          <Skeleton className="h-4 w-96 max-w-full" />
          <Skeleton className="h-4 w-48 max-w-full" />
        </div>
      </div>
      {[0, 1].map((section) => (
        <div key={section} className="space-y-4" aria-hidden="true">
          <Skeleton className="h-7 w-44" />
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            {[0, 1].map((item) => (
              <div
                key={item}
                className="flex items-start justify-between gap-4 rounded-2xl border border-line bg-card p-5"
              >
                <div className="min-w-0 flex-1 space-y-2">
                  <Skeleton className="h-5 w-40" />
                  <Skeleton className="h-4 w-56 max-w-full" />
                  <Skeleton className="mt-2 h-4 w-16" />
                </div>
                <div className="flex shrink-0 flex-col items-end gap-2">
                  <Skeleton className="h-16 w-16 rounded-xl" />
                  <Skeleton className="h-10 w-24 rounded-full" />
                </div>
              </div>
            ))}
          </div>
        </div>
      ))}
    </div>
  )
}

export function CartSkeleton({ label = 'Checking item availability…' }: { label?: string }) {
  return (
    <div className="mt-8 space-y-4" role="status" aria-busy="true">
      <span className="sr-only">{label}</span>
      {[0, 1].map((index) => (
        <div
          key={index}
          aria-hidden="true"
          className="flex items-center justify-between gap-4 rounded-2xl border border-line bg-card p-4"
        >
          <div className="space-y-2">
            <Skeleton className="h-5 w-40" />
            <Skeleton className="h-4 w-24" />
          </div>
          <Skeleton className="h-10 w-28 rounded-full" />
        </div>
      ))}
    </div>
  )
}

export function ManagementSkeleton({ label = 'Loading restaurant workspace…' }: { label?: string }) {
  return (
    <div className="mt-8 space-y-8" role="status" aria-busy="true">
      <span className="sr-only">{label}</span>
      <div className="rounded-3xl border border-line bg-card p-6 sm:p-8" aria-hidden="true">
        <Skeleton className="h-7 w-48" />
        <div className="mt-5 grid gap-4 sm:grid-cols-2">
          <Skeleton className="h-11 w-full" />
          <Skeleton className="h-11 w-full" />
          <Skeleton className="h-24 w-full sm:col-span-2" />
        </div>
      </div>
      <div className="rounded-3xl border border-line bg-card p-6 sm:p-8" aria-hidden="true">
        <Skeleton className="h-7 w-40" />
        <div className="mt-5 space-y-3">
          {[0, 1, 2].map((index) => (
            <Skeleton key={index} className="h-16 w-full rounded-2xl" />
          ))}
        </div>
      </div>
    </div>
  )
}

export function ApplicationsListSkeleton({ label = 'Loading applications…' }: { label?: string }) {
  return (
    <div className="mt-6 space-y-4" role="status" aria-busy="true">
      <span className="sr-only">{label}</span>
      {[0, 1, 2].map((index) => (
        <div
          key={index}
          aria-hidden="true"
          className="rounded-2xl border border-line bg-card p-5 space-y-3"
        >
          <div className="flex items-center justify-between gap-3">
            <Skeleton className="h-6 w-48" />
            <Skeleton className="h-6 w-20 rounded-full" />
          </div>
          <Skeleton className="h-4 w-64 max-w-full" />
          <div className="flex gap-2 pt-2">
            <Skeleton className="h-10 w-24 rounded-full" />
            <Skeleton className="h-10 w-24 rounded-full" />
          </div>
        </div>
      ))}
    </div>
  )
}

export function AccountProfileSkeleton({ label = 'Loading account details…' }: { label?: string }) {
  return (
    <div className="mt-8 space-y-6" role="status" aria-busy="true">
      <span className="sr-only">{label}</span>
      <div className="rounded-3xl border border-line bg-card p-6 sm:p-8 space-y-4" aria-hidden="true">
        <Skeleton className="h-6 w-40" />
        <Skeleton className="h-11 w-full" />
        <Skeleton className="h-11 w-full" />
        <Skeleton className="h-20 w-full" />
      </div>
    </div>
  )
}

export function RouteSuspenseFallback() {
  return (
    <div className="mx-auto max-w-6xl px-5 py-12" role="status" aria-busy="true">
      <span className="sr-only">Loading page…</span>
      <div className="space-y-4" aria-hidden="true">
        <Skeleton className="h-4 w-28" />
        <Skeleton className="h-10 w-72 max-w-full" />
        <Skeleton className="h-5 w-96 max-w-full" />
      </div>
      <div className="mt-8 grid gap-4 sm:grid-cols-2" aria-hidden="true">
        <Skeleton className="h-44 w-full rounded-2xl" />
        <Skeleton className="h-44 w-full rounded-2xl" />
      </div>
    </div>
  )
}
