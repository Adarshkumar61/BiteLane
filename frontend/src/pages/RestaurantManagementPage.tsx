import { useState, type FormEvent } from 'react'
import { Link, useParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useOptionalAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { ItemThumbnail } from '@/components/menu/ItemThumbnail'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import {
  AccountProfileSkeleton,
  ManagementSkeleton,
} from '@/components/ui/Skeleton'
import {
  createRestaurantCategory,
  createRestaurantMenuItem,
  deleteRestaurantCategory,
  deleteRestaurantMenuItem,
  fetchMyRestaurants,
  fetchRestaurant,
  fetchRestaurantCategories,
  fetchRestaurantMenuItems,
  updateRestaurant,
  updateRestaurantCategory,
  updateRestaurantMenuItem,
  updateRestaurantMenuItemAvailability,
} from '@/lib/api'
import type {
  MenuCategory,
  MenuCategoryCreate,
  MenuCategoryUpdate,
  RestaurantMenuItem,
  RestaurantMenuItemCreate,
  RestaurantMenuItemUpdate,
  RestaurantProfileUpdate,
} from '@/types'

type Operation =
  | { kind: 'profile'; changes: RestaurantProfileUpdate }
  | { kind: 'category-create'; category: MenuCategoryCreate }
  | { kind: 'category-update'; categoryId: string; changes: MenuCategoryUpdate }
  | { kind: 'category-delete'; categoryId: string }
  | { kind: 'item-create'; item: RestaurantMenuItemCreate }
  | { kind: 'item-update'; itemId: string; changes: RestaurantMenuItemUpdate }
  | { kind: 'item-delete'; itemId: string }
  | { kind: 'availability'; itemId: string; isAvailable: boolean }

function RestaurantProfileForm({
  restaurant,
  canEditName,
  disabled,
  onSave,
}: {
  restaurant: Awaited<ReturnType<typeof fetchRestaurant>>
  canEditName: boolean
  disabled: boolean
  onSave: (changes: RestaurantProfileUpdate) => void
}) {
  const [name, setName] = useState(restaurant.name)
  const [description, setDescription] = useState(restaurant.description ?? '')
  const [address, setAddress] = useState(restaurant.address ?? '')
  const [phone, setPhone] = useState(restaurant.phone ?? '')

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const changes: RestaurantProfileUpdate = {
      description: description.trim() || null,
      address: address.trim() || null,
      phone: phone.trim() || null,
    }
    if (canEditName) {
      changes.name = name.trim()
    }
    onSave(changes)
  }

  return (
    <section className="mt-8 rounded-2xl border border-line bg-card p-6">
      <h2 className="font-display text-2xl font-semibold">Restaurant profile</h2>
      <form className="mt-5 space-y-4" onSubmit={submit}>
        <label className="block text-sm font-medium">
          Restaurant name
          <input
            className="mt-2 w-full rounded-xl border border-line bg-paper px-4 py-3"
            value={name}
            onChange={(event) => setName(event.target.value)}
            maxLength={200}
            required
            disabled={!canEditName || disabled}
          />
        </label>
        <label className="block text-sm font-medium">
          Description
          <textarea
            className="mt-2 w-full rounded-xl border border-line bg-paper px-4 py-3"
            value={description}
            onChange={(event) => setDescription(event.target.value)}
            rows={3}
            disabled={disabled}
          />
        </label>
        <label className="block text-sm font-medium">
          Address
          <textarea
            className="mt-2 w-full rounded-xl border border-line bg-paper px-4 py-3"
            value={address}
            onChange={(event) => setAddress(event.target.value)}
            rows={2}
            disabled={disabled}
          />
        </label>
        <label className="block text-sm font-medium">
          Phone
          <input
            className="mt-2 w-full rounded-xl border border-line bg-paper px-4 py-3"
            type="tel"
            value={phone}
            onChange={(event) => setPhone(event.target.value)}
            maxLength={32}
            disabled={disabled}
          />
        </label>
        <p className="text-sm text-ink-muted">Restaurant URL slug: {restaurant.slug}</p>
        <Button type="submit" disabled={disabled}>
          Save profile
        </Button>
      </form>
    </section>
  )
}

function CategoryManager({
  categories,
  canManage,
  disabled,
  onCreate,
  onUpdate,
  onDelete,
}: {
  categories: MenuCategory[]
  canManage: boolean
  disabled: boolean
  onCreate: (category: MenuCategoryCreate, onSuccess: () => void) => void
  onUpdate: (
    categoryId: string,
    changes: MenuCategoryUpdate,
    onSuccess?: () => void,
  ) => void
  onDelete: (categoryId: string) => void
}) {
  const [name, setName] = useState('')
  const [displayOrder, setDisplayOrder] = useState('0')
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editName, setEditName] = useState('')
  const [editOrder, setEditOrder] = useState('0')

  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    onCreate(
      { name: name.trim(), display_order: Number(displayOrder) },
      () => {
        setName('')
        setDisplayOrder('0')
      },
    )
  }

  function beginEdit(category: MenuCategory) {
    setEditingId(category.id)
    setEditName(category.name)
    setEditOrder(String(category.display_order))
  }

  function saveEdit(event: FormEvent<HTMLFormElement>, categoryId: string) {
    event.preventDefault()
    onUpdate(
      categoryId,
      {
        name: editName.trim(),
        display_order: Number(editOrder),
      },
      () => setEditingId(null),
    )
  }

  return (
    <section className="mt-8 rounded-2xl border border-line bg-card p-6">
      <h2 className="font-display text-2xl font-semibold">Menu categories</h2>
      {canManage ? (
        <form className="mt-5 flex flex-wrap items-end gap-3" onSubmit={create}>
          <label className="min-w-52 flex-1 text-sm font-medium">
            Category name
            <input
              className="mt-2 w-full rounded-xl border border-line bg-paper px-4 py-3"
              value={name}
              onChange={(event) => setName(event.target.value)}
              maxLength={200}
              required
              disabled={disabled}
            />
          </label>
          <label className="w-32 text-sm font-medium">
            Display order
            <input
              className="mt-2 w-full rounded-xl border border-line bg-paper px-3 py-3"
              type="number"
              min="0"
              step="1"
              value={displayOrder}
              onChange={(event) => setDisplayOrder(event.target.value)}
              disabled={disabled}
            />
          </label>
          <Button type="submit" disabled={disabled}>Add category</Button>
        </form>
      ) : null}
      {categories.length === 0 ? (
        <p className="mt-5 text-ink-muted">No menu categories yet.</p>
      ) : (
        <ul className="mt-5 divide-y divide-line">
          {categories.map((category) => (
            <li className="py-4" key={category.id}>
              {editingId === category.id ? (
                <form
                  className="flex flex-wrap items-end gap-3"
                  onSubmit={(event) => saveEdit(event, category.id)}
                >
                  <label className="min-w-48 flex-1 text-sm">
                    Name
                    <input
                      className="mt-1 w-full rounded-lg border border-line bg-paper px-3 py-2"
                      value={editName}
                      onChange={(event) => setEditName(event.target.value)}
                      maxLength={200}
                      required
                      disabled={disabled}
                    />
                  </label>
                  <label className="w-28 text-sm">
                    Order
                    <input
                      className="mt-1 w-full rounded-lg border border-line bg-paper px-3 py-2"
                      type="number"
                      min="0"
                      step="1"
                      value={editOrder}
                      onChange={(event) => setEditOrder(event.target.value)}
                      disabled={disabled}
                    />
                  </label>
                  <Button type="submit" disabled={disabled}>Save</Button>
                  <Button variant="ghost" onClick={() => setEditingId(null)}>Cancel</Button>
                </form>
              ) : (
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <p className="font-semibold">{category.name}</p>
                    <p className="text-sm text-ink-muted">
                      Order {category.display_order} · {category.is_active ? 'Active' : 'Inactive'}
                    </p>
                  </div>
                  {canManage ? (
                    <div className="flex flex-wrap gap-2">
                      <Button variant="ghost" disabled={disabled} onClick={() => beginEdit(category)}>
                        Edit
                      </Button>
                      <Button
                        variant="ghost"
                        disabled={disabled}
                        onClick={() => onUpdate(category.id, { is_active: !category.is_active })}
                      >
                        {category.is_active ? 'Deactivate' : 'Reactivate'}
                      </Button>
                      <Button
                        variant="ghost"
                        disabled={disabled}
                        onClick={() => {
                          if (window.confirm(`Delete ${category.name}?`)) {
                            onDelete(category.id)
                          }
                        }}
                      >
                        Delete
                      </Button>
                    </div>
                  ) : null}
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

function MenuItemForm({
  item,
  categories,
  disabled,
  onSave,
  onCancel,
}: {
  item?: RestaurantMenuItem
  categories: MenuCategory[]
  disabled: boolean
  onSave: (changes: RestaurantMenuItemCreate, onSuccess: () => void) => void
  onCancel?: () => void
}) {
  const [name, setName] = useState(item?.name ?? '')
  const [description, setDescription] = useState(item?.description ?? '')
  const [price, setPrice] = useState(item?.price ?? '')
  const [imageUrl, setImageUrl] = useState(item?.image_url ?? '')
  const [categoryId, setCategoryId] = useState(item?.category_id ?? '')

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    onSave(
      {
        name: name.trim(),
        description: description.trim() || null,
        price: price.trim(),
        image_url: imageUrl.trim() || null,
        category_id: categoryId || null,
      },
      () => {
        if (!item) {
          setName('')
          setDescription('')
          setPrice('')
          setImageUrl('')
          setCategoryId('')
        }
      },
    )
  }

  return (
    <form className="grid gap-3 sm:grid-cols-2" onSubmit={submit}>
      <label className="text-sm font-medium">
        Item name
        <input
          className="mt-1 w-full rounded-lg border border-line bg-paper px-3 py-2"
          value={name}
          onChange={(event) => setName(event.target.value)}
          maxLength={200}
          required
          disabled={disabled}
        />
      </label>
      <label className="text-sm font-medium">
        Price (INR)
        <input
          className="mt-1 w-full rounded-lg border border-line bg-paper px-3 py-2"
          type="number"
          min="0"
          step="0.01"
          inputMode="decimal"
          value={price}
          onChange={(event) => setPrice(event.target.value)}
          required
          disabled={disabled}
        />
      </label>
      <label className="text-sm font-medium sm:col-span-2">
        Description
        <textarea
          className="mt-1 w-full rounded-lg border border-line bg-paper px-3 py-2"
          value={description}
          onChange={(event) => setDescription(event.target.value)}
          rows={2}
          disabled={disabled}
        />
      </label>
      <label className="text-sm font-medium">
        Category
        <select
          className="mt-1 w-full rounded-lg border border-line bg-paper px-3 py-2"
          value={categoryId}
          onChange={(event) => setCategoryId(event.target.value)}
          disabled={disabled}
        >
          <option value="">Uncategorized</option>
          {categories.map((category) => (
            <option key={category.id} value={category.id}>
              {category.name}{category.is_active ? '' : ' (inactive)'}
            </option>
          ))}
        </select>
      </label>
      <label className="text-sm font-medium">
        Image URL
        <input
          className="mt-1 w-full rounded-lg border border-line bg-paper px-3 py-2"
          type="url"
          value={imageUrl}
          onChange={(event) => setImageUrl(event.target.value)}
          disabled={disabled}
        />
      </label>
      <div className="flex gap-2 sm:col-span-2">
        <Button type="submit" disabled={disabled}>Save item</Button>
        {onCancel ? (
          <Button variant="ghost" disabled={disabled} onClick={onCancel}>Cancel</Button>
        ) : null}
      </div>
    </form>
  )
}

function MenuItemManager({
  items,
  categories,
  canManage,
  disabled,
  onCreate,
  onUpdate,
  onDelete,
  onAvailability,
}: {
  items: RestaurantMenuItem[]
  categories: MenuCategory[]
  canManage: boolean
  disabled: boolean
  onCreate: (
    item: RestaurantMenuItemCreate,
    onSuccess: () => void,
  ) => void
  onUpdate: (
    itemId: string,
    changes: RestaurantMenuItemUpdate,
    onSuccess: () => void,
  ) => void
  onDelete: (itemId: string) => void
  onAvailability: (itemId: string, isAvailable: boolean) => void
}) {
  const [editingId, setEditingId] = useState<string | null>(null)

  return (
    <section
      id="availability"
      className="mt-8 scroll-mt-28 rounded-2xl border border-line bg-card p-6"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-display text-2xl font-semibold">
          Menu items &amp; availability controls
        </h2>
        <span className="text-xs font-medium text-ink-muted">
          {items.filter((entry) => entry.is_available).length} of {items.length} available
        </span>
      </div>
      {canManage ? (
        <div className="mt-5 border-b border-line pb-6">
          <h3 className="mb-4 font-semibold">Add an item</h3>
          <MenuItemForm
            categories={categories}
            disabled={disabled}
            onSave={onCreate}
          />
        </div>
      ) : null}
      {items.length === 0 ? (
        <p className="mt-5 text-ink-muted">No menu items yet.</p>
      ) : (
        <ul className="divide-y divide-line">
          {items.map((item) => {
            const categoryName =
              categories.find((category) => category.id === item.category_id)?.name ??
              'Uncategorized'
            return (
              <li
                className={`py-5 transition ${
                  item.is_available ? '' : 'rounded-xl bg-paper/70 px-3 opacity-65'
                }`}
                key={item.id}
              >
                {editingId === item.id && canManage ? (
                  <>
                    <h3 className="mb-3 font-semibold">Edit {item.name}</h3>
                    <MenuItemForm
                      key={JSON.stringify([
                        item.id,
                        item.name,
                        item.description,
                        item.price,
                        item.image_url,
                        item.category_id,
                      ])}
                      item={item}
                      categories={categories}
                      disabled={disabled}
                      onSave={(changes, onSuccess) =>
                        onUpdate(item.id, changes, () => {
                          onSuccess()
                          setEditingId(null)
                        })
                      }
                      onCancel={() => setEditingId(null)}
                    />
                  </>
                ) : (
                  <div className="flex flex-wrap items-start justify-between gap-4">
                    <div className="flex min-w-0 flex-1 items-start gap-4">
                      <ItemThumbnail
                        imageUrl={item.image_url}
                        categoryName={categoryName}
                        itemName={item.name}
                      />
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <h3 className="font-semibold">{item.name}</h3>
                          {item.is_available ? (
                            <span className="rounded-full border border-sage/30 bg-sage/10 px-2.5 py-0.5 text-xs font-semibold text-sage">
                              In Stock
                            </span>
                          ) : (
                            <span className="rounded-full border border-red-200 bg-red-50 px-2.5 py-0.5 text-xs font-semibold text-red-700">
                              Out of Stock
                            </span>
                          )}
                        </div>
                        {item.description ? (
                          <p className="mt-1 text-sm text-ink-muted">{item.description}</p>
                        ) : null}
                        <p className="mt-1 text-sm font-medium">₹{item.price}</p>
                        <p className="text-sm text-ink-muted">Category: {categoryName}</p>
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <Button
                        variant={item.is_available ? 'secondary' : 'primary'}
                        disabled={disabled}
                        onClick={() => onAvailability(item.id, !item.is_available)}
                      >
                        {item.is_available ? 'Mark Out of Stock' : 'Mark Available'}
                      </Button>
                      {canManage ? (
                        <>
                          <Button
                            variant="ghost"
                            disabled={disabled}
                            onClick={() => setEditingId(item.id)}
                          >
                            Edit
                          </Button>
                          <Button
                            variant="ghost"
                            disabled={disabled}
                            onClick={() => {
                              if (
                                window.confirm(
                                  `Delete ${item.name}? Historical order details will be preserved.`,
                                )
                              ) {
                                onDelete(item.id)
                              }
                            }}
                          >
                            Delete
                          </Button>
                        </>
                      ) : null}
                    </div>
                  </div>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}

export function RestaurantManagementPage() {
  const { restaurantId = '' } = useParams()
  const auth = useOptionalAuth()
  const userId = auth?.session?.user.id ?? 'anonymous'
  const queryClient = useQueryClient()
  const membershipsQuery = useQuery({
    queryKey: ['restaurants', userId, 'mine'],
    queryFn: ({ signal }) => fetchMyRestaurants({ signal }),
  })
  const membership = membershipsQuery.data?.find((item) => item.id === restaurantId)
  const approved = membership?.status === 'approved'
  const restaurantQuery = useQuery({
    queryKey: ['restaurant', userId, restaurantId],
    queryFn: ({ signal }) => fetchRestaurant(restaurantId, { signal }),
    enabled: Boolean(approved),
  })
  const categoriesQuery = useQuery({
    queryKey: ['restaurant', userId, restaurantId, 'categories'],
    queryFn: ({ signal }) => fetchRestaurantCategories(restaurantId, { signal }),
    enabled: Boolean(approved),
  })
  const itemsQuery = useQuery({
    queryKey: ['restaurant', userId, restaurantId, 'items'],
    queryFn: ({ signal }) => fetchRestaurantMenuItems(restaurantId, { signal }),
    enabled: Boolean(approved),
  })
  const [success, setSuccess] = useState<string | null>(null)
  const mutation = useMutation({
    mutationFn: async (operation: Operation) => {
      switch (operation.kind) {
        case 'profile':
          return updateRestaurant(restaurantId, operation.changes)
        case 'category-create':
          return createRestaurantCategory(restaurantId, operation.category)
        case 'category-update':
          return updateRestaurantCategory(
            restaurantId,
            operation.categoryId,
            operation.changes,
          )
        case 'category-delete':
          return deleteRestaurantCategory(restaurantId, operation.categoryId)
        case 'item-create':
          return createRestaurantMenuItem(restaurantId, operation.item)
        case 'item-update':
          return updateRestaurantMenuItem(
            restaurantId,
            operation.itemId,
            operation.changes,
          )
        case 'item-delete':
          return deleteRestaurantMenuItem(restaurantId, operation.itemId)
        case 'availability':
          return updateRestaurantMenuItemAvailability(
            restaurantId,
            operation.itemId,
            operation.isAvailable,
          )
      }
    },
    onMutate: async (operation) => {
      if (operation.kind !== 'availability') {
        return undefined
      }
      const itemsKey = ['restaurant', userId, restaurantId, 'items'] as const
      await queryClient.cancelQueries({ queryKey: itemsKey })
      const previousItems = queryClient.getQueryData<RestaurantMenuItem[]>(itemsKey)
      queryClient.setQueryData<RestaurantMenuItem[]>(itemsKey, (current) =>
        current?.map((entry) =>
          entry.id === operation.itemId
            ? { ...entry, is_available: operation.isAvailable }
            : entry,
        ),
      )
      return { previousItems }
    },
    onError: (_error, operation, context) => {
      if (operation.kind === 'availability' && context?.previousItems !== undefined) {
        queryClient.setQueryData(
          ['restaurant', userId, restaurantId, 'items'],
          context.previousItems,
        )
      }
    },
    onSuccess: async (result, operation) => {
      if (operation.kind === 'availability') {
        const updatedItem = result as RestaurantMenuItem
        queryClient.setQueryData<RestaurantMenuItem[]>(
          ['restaurant', userId, restaurantId, 'items'],
          (current) =>
            current?.map((entry) =>
              entry.id === updatedItem.id ? updatedItem : entry,
            ) ?? [updatedItem],
        )
        void queryClient.invalidateQueries({ queryKey: ['public-restaurant'] })
        return
      }

      if (operation.kind === 'profile') {
        await Promise.all([
          queryClient.invalidateQueries({ queryKey: ['restaurant', userId, restaurantId] }),
          queryClient.invalidateQueries({ queryKey: ['restaurants', userId, 'mine'] }),
          queryClient.invalidateQueries({ queryKey: ['public-restaurants'] }),
        ])
        return
      }

      if (
        operation.kind === 'category-create' ||
        operation.kind === 'category-update' ||
        operation.kind === 'category-delete'
      ) {
        await Promise.all([
          queryClient.invalidateQueries({
            queryKey: ['restaurant', userId, restaurantId, 'categories'],
          }),
          queryClient.invalidateQueries({ queryKey: ['public-restaurant'] }),
        ])
        return
      }

      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: ['restaurant', userId, restaurantId, 'items'],
        }),
        queryClient.invalidateQueries({ queryKey: ['public-restaurant'] }),
      ])
    },
  })

  function run(
    operation: Operation,
    message: string,
    onSuccess?: () => void,
  ) {
    if (mutation.isPending) {
      return
    }
    setSuccess(null)
    mutation.mutate(operation, {
      onSuccess: () => {
        setSuccess(message)
        onSuccess?.()
      },
    })
  }

  return (
    <AppShell>
      <Container className="max-w-5xl py-16">
        <Link className="text-sm font-semibold underline" to="/restaurants">
          Back to your restaurants
        </Link>
        {membershipsQuery.isPending ? (
          <ManagementSkeleton label="Checking restaurant access…" />
        ) : membershipsQuery.isError ? (
          <p className="mt-6 text-sm text-red-700" role="alert">
            {membershipsQuery.error.message}
          </p>
        ) : !membership ? (
          <p className="mt-6 text-sm text-red-700" role="alert">
            You do not have access to this restaurant.
          </p>
        ) : !approved ? (
          <section className="mt-8 rounded-2xl border border-line bg-card p-6">
            <h1 className="font-display text-3xl font-semibold">{membership.name}</h1>
            <p className="mt-3 text-ink-muted">
              This restaurant is {membership.status}. Restaurant operations are available only after approval.
            </p>
          </section>
        ) : restaurantQuery.isPending ? (
          <AccountProfileSkeleton label="Loading restaurant profile…" />
        ) : restaurantQuery.isError ? (
          <p className="mt-6 text-sm text-red-700" role="alert">
            {restaurantQuery.error.message}
          </p>
        ) : (
          <>
            <h1 className="mt-6 font-display text-3xl font-semibold">
              {restaurantQuery.data.name}
            </h1>
            <p className="mt-2 text-sm text-ink-muted">
              Your role: <span className="capitalize">{membership.role}</span>
            </p>
            <div className="mt-4 flex flex-wrap gap-2.5">
              <Link
                className={buttonClassName('primary')}
                to={`/restaurants/${encodeURIComponent(restaurantId)}/orders`}
              >
                Incoming orders
              </Link>
              <a className={buttonClassName('ghost')} href="#availability">
                Availability controls
              </a>
            </div>
            {success ? <p className="mt-5 text-sm text-sage" role="status">{success}</p> : null}
            {mutation.isError ? (
              <p className="mt-5 text-sm text-red-700" role="alert">
                {mutation.error.message}
              </p>
            ) : null}
            {categoriesQuery.isError || itemsQuery.isError ? (
              <p className="mt-5 text-sm text-red-700" role="alert">
                {categoriesQuery.error?.message ?? itemsQuery.error?.message}
              </p>
            ) : null}
            {membership.role === 'owner' || membership.role === 'manager' ? (
              <RestaurantProfileForm
                key={JSON.stringify([
                  restaurantQuery.data.id,
                  restaurantQuery.data.updated_at,
                  restaurantQuery.data.name,
                  restaurantQuery.data.description,
                  restaurantQuery.data.address,
                  restaurantQuery.data.phone,
                ])}
                restaurant={restaurantQuery.data}
                canEditName={membership.role === 'owner'}
                disabled={mutation.isPending}
                onSave={(changes) => run({ kind: 'profile', changes }, 'Profile saved.')}
              />
            ) : (
              <section className="mt-8 rounded-2xl border border-line bg-card p-6">
                <h2 className="font-display text-2xl font-semibold">Restaurant profile</h2>
                <p className="mt-4">{restaurantQuery.data.description}</p>
                <p className="mt-2 text-sm text-ink-muted">{restaurantQuery.data.address}</p>
                <p className="mt-1 text-sm text-ink-muted">{restaurantQuery.data.phone}</p>
                <p className="mt-2 text-xs text-ink-muted">Slug: {restaurantQuery.data.slug}</p>
              </section>
            )}
            {categoriesQuery.isPending || itemsQuery.isPending ? (
              <ManagementSkeleton label="Loading menu…" />
            ) : categoriesQuery.data && itemsQuery.data ? (
              <>
                <CategoryManager
                  categories={categoriesQuery.data}
                  canManage={membership.role !== 'staff'}
                  disabled={mutation.isPending}
                  onCreate={(category, onSuccess) =>
                    run(
                      { kind: 'category-create', category },
                      'Category created.',
                      onSuccess,
                    )
                  }
                  onUpdate={(categoryId, changes, onSuccess) =>
                    run(
                      { kind: 'category-update', categoryId, changes },
                      'Category updated.',
                      onSuccess,
                    )
                  }
                  onDelete={(categoryId) =>
                    run({ kind: 'category-delete', categoryId }, 'Category deleted.')
                  }
                />
                <MenuItemManager
                  items={itemsQuery.data}
                  categories={categoriesQuery.data}
                  canManage={membership.role !== 'staff'}
                  disabled={mutation.isPending}
                  onCreate={(item, onSuccess) =>
                    run(
                      { kind: 'item-create', item },
                      'Menu item created.',
                      onSuccess,
                    )
                  }
                  onUpdate={(itemId, changes, onSuccess) =>
                    run(
                      { kind: 'item-update', itemId, changes },
                      'Menu item updated.',
                      onSuccess,
                    )
                  }
                  onDelete={(itemId) =>
                    run({ kind: 'item-delete', itemId }, 'Menu item deleted.')
                  }
                  onAvailability={(itemId, isAvailable) =>
                    run(
                      { kind: 'availability', itemId, isAvailable },
                      'Availability updated.',
                    )
                  }
                />
              </>
            ) : null}
          </>
        )}
      </Container>
    </AppShell>
  )
}
