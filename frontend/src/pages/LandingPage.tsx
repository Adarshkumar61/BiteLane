import {
  Building2,
  ClipboardList,
  ShieldCheck,
  Store,
  Users,
  UtensilsCrossed,
} from 'lucide-react'
import { AppShell } from '@/components/layout/AppShell'
import { buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'

const steps = [
  {
    title: 'Campus restaurants join',
    body: 'Participating kitchens operate on BiteLane through a restaurant interface in the same application.',
  },
  {
    title: 'Customers order food',
    body: 'Students and campus customers use the customer interface to order from those restaurants.',
  },
  {
    title: 'The platform runs the marketplace',
    body: 'FastAPI owns privileged business operations. Payments will use Razorpay, with Razorpay Route for marketplace settlement when that phase is approved.',
  },
]

const roles = [
  {
    icon: Users,
    title: 'Customer',
    body: 'Browse campus restaurants and place orders when ordering is live.',
  },
  {
    icon: Store,
    title: 'Restaurant',
    body: 'Run day-to-day restaurant operations on the marketplace.',
  },
  {
    icon: ShieldCheck,
    title: 'Admin',
    body: 'Supervise the marketplace from the operator interface.',
  },
]

const previewPlaces = [
  { name: 'Campus kitchens', detail: 'Independent restaurants on the same marketplace' },
  { name: 'Shared catalog', detail: 'Menus and availability owned by each restaurant' },
  { name: 'One checkout later', detail: 'Cart, payments, and settlements are not live yet' },
]

export function LandingPage() {
  return (
    <AppShell>
      <section className="relative overflow-hidden border-b border-line">
        <div className="pointer-events-none absolute inset-0 bg-[radial-gradient(circle_at_top_right,#c2410c22,transparent_42%),radial-gradient(circle_at_bottom_left,#3f5c4b18,transparent_36%)]" />
        <Container className="relative grid gap-12 py-16 lg:grid-cols-[1.15fr_0.85fr] lg:items-center lg:py-24">
          <div>
            <p className="mb-4 inline-flex items-center gap-2 rounded-full border border-line bg-card px-3 py-1 text-xs font-semibold tracking-[0.18em] text-chili uppercase">
              <UtensilsCrossed size={14} aria-hidden />
              Campus food marketplace
            </p>
            <h1 className="font-display text-4xl leading-[1.1] font-semibold tracking-tight text-ink sm:text-6xl">
              Food from campus restaurants, on one lane.
            </h1>
            <p className="mt-6 max-w-xl text-lg leading-relaxed text-ink-muted">
              BiteLane is the marketplace between campus customers and the kitchens
              that feed them. One product. Three roles. Real payments when ordering
              ships — not a demo checkout.
            </p>
            <div className="mt-8 flex flex-wrap gap-3">
              <a href="#how-it-works" className={buttonClassName('primary')}>
                See how it works
              </a>
              <a href="#roles" className={buttonClassName('ghost')}>
                View roles
              </a>
            </div>
          </div>

          <div className="rounded-3xl border border-line bg-card p-6 shadow-[0_24px_80px_-40px_rgba(28,25,23,0.55)]">
            <p className="text-xs font-semibold tracking-[0.2em] text-ink-muted uppercase">
              Product preview
            </p>
            <ul className="mt-5 space-y-4">
              {previewPlaces.map((place) => (
                <li
                  key={place.name}
                  className="flex items-start justify-between gap-4 rounded-2xl border border-line bg-paper px-4 py-4"
                >
                  <div>
                    <p className="font-semibold text-ink">{place.name}</p>
                    <p className="mt-1 text-sm text-ink-muted">{place.detail}</p>
                  </div>
                  <ClipboardList className="mt-0.5 shrink-0 text-chili" size={18} aria-hidden />
                </li>
              ))}
            </ul>
            <p className="mt-5 text-sm text-ink-muted">
              Ordering, dashboards, and Razorpay checkout are not available in this
              phase. This page is the public surface of the live application shell.
            </p>
          </div>
        </Container>
      </section>

      <section id="how-it-works" className="scroll-mt-24 border-b border-line py-16 lg:py-20">
        <Container>
          <h2 className="font-display text-3xl font-semibold tracking-tight">How BiteLane works</h2>
          <p className="mt-3 max-w-2xl text-ink-muted">
            The marketplace stays a single application. Identity will use Supabase Auth.
            PostgreSQL remains the source of truth. FastAPI authorizes every privileged action.
          </p>
          <ol className="mt-10 grid gap-6 md:grid-cols-3">
            {steps.map((step, index) => (
              <li key={step.title} className="rounded-3xl border border-line bg-card p-6">
                <span className="font-display text-3xl text-chili">{String(index + 1).padStart(2, '0')}</span>
                <h3 className="mt-4 text-lg font-semibold">{step.title}</h3>
                <p className="mt-2 text-sm leading-relaxed text-ink-muted">{step.body}</p>
              </li>
            ))}
          </ol>
        </Container>
      </section>

      <section id="roles" className="scroll-mt-24 border-b border-line py-16 lg:py-20">
        <Container>
          <h2 className="font-display text-3xl font-semibold tracking-tight">Three interfaces, one product</h2>
          <p className="mt-3 max-w-2xl text-ink-muted">
            Role dashboards are not shipping in Phase 1. The role model is already fixed.
          </p>
          <div className="mt-10 grid gap-6 md:grid-cols-3">
            {roles.map((role) => (
              <article key={role.title} className="rounded-3xl border border-line bg-card p-6">
                <role.icon className="text-sage" size={28} aria-hidden />
                <h3 className="mt-4 font-display text-2xl">{role.title}</h3>
                <p className="mt-2 text-sm leading-relaxed text-ink-muted">{role.body}</p>
              </article>
            ))}
          </div>
        </Container>
      </section>

      <section id="restaurants" className="scroll-mt-24 py-16 lg:py-20">
        <Container className="grid gap-10 lg:grid-cols-[0.9fr_1.1fr] lg:items-center">
          <div>
            <p className="text-xs font-semibold tracking-[0.18em] text-chili uppercase">For kitchens</p>
            <h2 className="mt-3 font-display text-3xl font-semibold tracking-tight">
              Restaurants stay operators, not plugins.
            </h2>
            <p className="mt-4 text-ink-muted">
              Each restaurant works through the restaurant interface. Settlements will
              follow the approved Razorpay Route marketplace model once provider
              eligibility is confirmed. Nothing here simulates a payout.
            </p>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="rounded-3xl bg-sage p-6 text-paper">
              <Building2 size={24} aria-hidden />
              <h3 className="mt-4 font-display text-xl">Campus-first</h3>
              <p className="mt-2 text-sm text-paper/80">
                Built for campus restaurants and the people eating between classes.
              </p>
            </div>
            <div className="rounded-3xl bg-chili p-6 text-white">
              <ShieldCheck size={24} aria-hidden />
              <h3 className="mt-4 font-display text-xl">No fake rails</h3>
              <p className="mt-2 text-sm text-white/85">
                Payments, commissions, and refunds wait for the approved later phases.
              </p>
            </div>
          </div>
        </Container>
      </section>
    </AppShell>
  )
}
