import { useEffect, useMemo, useState, type ChangeEvent, type FormEvent } from 'react'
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
  deleteUnusedRestaurantMenuImage,
  fetchMyRestaurants,
  fetchRestaurant,
  fetchRestaurantCategories,
  fetchRestaurantMenuItems,
  submitApprovedVendorFssai,
  updateRestaurant,
  updateRestaurantCategory,
  updateRestaurantMenuItem,
  updateRestaurantMenuItemAvailability,
  uploadApprovedVendorFssaiDocument,
  uploadRestaurantMenuImage,
} from '@/lib/api'
import {
  ALLOWED_MENU_IMAGE_MIME_TYPES,
  MAX_MENU_IMAGE_UPLOAD_BYTES,
  isBundledDefaultMenuImage,
} from '@/lib/default-menu-images'
import type {
  FssaiMode,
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
  | {
      kind: 'category-delete'
      categoryId: string
      reassignToCategoryId?: string | null
      uncategorizeItems?: boolean
    }
  | { kind: 'item-create'; item: RestaurantMenuItemCreate }
  | { kind: 'item-update'; itemId: string; changes: RestaurantMenuItemUpdate }
  | { kind: 'item-delete'; itemId: string }
  | { kind: 'availability'; itemId: string; isAvailable: boolean }

const WEEKDAY_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: 'mon', label: 'Mon' },
  { value: 'tue', label: 'Tue' },
  { value: 'wed', label: 'Wed' },
  { value: 'thu', label: 'Thu' },
  { value: 'fri', label: 'Fri' },
  { value: 'sat', label: 'Sat' },
  { value: 'sun', label: 'Sun' },
]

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
  const [isClosed, setIsClosed] = useState(Boolean(restaurant.is_closed))
  const [openingTime, setOpeningTime] = useState(restaurant.opening_time ?? '')
  const [closingTime, setClosingTime] = useState(restaurant.closing_time ?? '')
  const [closedDays, setClosedDays] = useState<string[]>(restaurant.closed_days ?? [])
  const [scheduleError, setScheduleError] = useState<string | null>(null)

  function toggleClosedDay(day: string) {
    setClosedDays((current) =>
      current.includes(day) ? current.filter((d) => d !== day) : [...current, day],
    )
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setScheduleError(null)
    const trimmedOpen = openingTime.trim()
    const trimmedClose = closingTime.trim()
    if ((trimmedOpen === '') !== (trimmedClose === '')) {
      setScheduleError('Enter both opening and closing times, or clear both for open 24-hour scheduling.')
      return
    }
    if (trimmedOpen && trimmedOpen === trimmedClose) {
      setScheduleError('Opening time and closing time must be different.')
      return
    }
    const changes: RestaurantProfileUpdate = {
      description: description.trim() || null,
      address: address.trim() || null,
      phone: phone.trim() || null,
      is_closed: isClosed,
      opening_time: trimmedOpen || null,
      closing_time: trimmedClose || null,
      closed_days: closedDays,
      timezone: restaurant.timezone || 'Asia/Kolkata',
    }
    if (canEditName) {
      changes.name = name.trim()
    }
    onSave(changes)
  }

  return (
    <section className="mt-8 rounded-2xl border border-line bg-card p-6">
      <h2 className="font-display text-2xl font-semibold">Restaurant profile &amp; hours</h2>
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

        <fieldset className="space-y-4 rounded-xl border border-line bg-paper p-4">
          <legend className="px-1 text-sm font-semibold text-ink">
            Daily schedule ({restaurant.timezone || 'Asia/Kolkata'})
          </legend>
          <label className="flex items-center gap-2.5 text-sm font-medium text-ink">
            <input
              type="checkbox"
              checked={isClosed}
              onChange={(event) => setIsClosed(event.target.checked)}
              disabled={disabled}
            />
            Temporarily closed (pause incoming orders)
          </label>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block text-sm font-medium">
              Opening time
              <input
                className="mt-1 w-full rounded-lg border border-line bg-card px-3 py-2"
                type="time"
                value={openingTime}
                onChange={(event) => setOpeningTime(event.target.value)}
                disabled={disabled}
              />
            </label>
            <label className="block text-sm font-medium">
              Closing time
              <input
                className="mt-1 w-full rounded-lg border border-line bg-card px-3 py-2"
                type="time"
                value={closingTime}
                onChange={(event) => setClosingTime(event.target.value)}
                disabled={disabled}
              />
            </label>
          </div>
          <p className="text-xs text-ink-muted">
            Supports overnight closing past midnight (e.g. 20:00 to 02:00). Clear both times to stay open all hours.
          </p>
          <div>
            <p className="text-xs font-semibold text-ink">Weekly closed days</p>
            <div className="mt-2 flex flex-wrap gap-2">
              {WEEKDAY_OPTIONS.map((day) => {
                const selected = closedDays.includes(day.value)
                return (
                  <button
                    key={day.value}
                    type="button"
                    aria-pressed={selected}
                    disabled={disabled}
                    onClick={() => toggleClosedDay(day.value)}
                    className={`rounded-full border px-3 py-1 text-xs font-semibold transition ${
                      selected
                        ? 'border-red-300 bg-red-50 text-red-700'
                        : 'border-line bg-card text-ink hover:border-ink/40'
                    }`}
                  >
                    {day.label}
                  </button>
                )
              })}
            </div>
          </div>
          {scheduleError ? (
            <p className="text-sm text-red-700" role="alert">
              {scheduleError}
            </p>
          ) : null}
        </fieldset>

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
  items,
  canManage,
  disabled,
  onCreate,
  onUpdate,
  onDelete,
}: {
  categories: MenuCategory[]
  items: RestaurantMenuItem[]
  canManage: boolean
  disabled: boolean
  onCreate: (category: MenuCategoryCreate, onSuccess: () => void) => void
  onUpdate: (
    categoryId: string,
    changes: MenuCategoryUpdate,
    onSuccess?: () => void,
  ) => void
  onDelete: (
    categoryId: string,
    options?: { reassignToCategoryId?: string | null; uncategorizeItems?: boolean },
    onSuccess?: () => void,
  ) => void
}) {
  const [name, setName] = useState('')
  const [displayOrder, setDisplayOrder] = useState('0')
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editName, setEditName] = useState('')
  const [editOrder, setEditOrder] = useState('0')
  const [deletingCategoryId, setDeletingCategoryId] = useState<string | null>(null)
  const [reassignTarget, setReassignTarget] = useState<string>('uncategorized')

  const sortedCategories = useMemo(
    () =>
      [...categories].sort(
        (a, b) => a.display_order - b.display_order || a.name.localeCompare(b.name),
      ),
    [categories],
  )

  const itemCountByCategory = useMemo(() => {
    const counts = new Map<string, number>()
    for (const item of items) {
      if (item.category_id) {
        counts.set(item.category_id, (counts.get(item.category_id) ?? 0) + 1)
      }
    }
    return counts
  }, [items])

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
    setDeletingCategoryId(null)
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

  function moveCategory(index: number, direction: -1 | 1) {
    const current = sortedCategories[index]
    const neighbor = sortedCategories[index + direction]
    if (!current || !neighbor) {
      return
    }
    const nextOrder =
      neighbor.display_order === current.display_order
        ? Math.max(0, current.display_order + direction)
        : neighbor.display_order
    onUpdate(current.id, { display_order: nextOrder })
  }

  function beginDelete(category: MenuCategory) {
    setEditingId(null)
    setDeletingCategoryId(category.id)
    const fallbackTarget =
      sortedCategories.find((entry) => entry.id !== category.id)?.id ?? 'uncategorized'
    setReassignTarget(fallbackTarget)
  }

  return (
    <section className="mt-8 rounded-2xl border border-line bg-card p-4 sm:p-6">
      <h2 className="font-display text-2xl font-semibold">Menu categories</h2>
      {canManage ? (
        <form className="mt-5 flex flex-wrap items-end gap-3" onSubmit={create}>
          <label className="min-w-44 flex-1 text-sm font-medium">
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
          <label className="w-28 text-sm font-medium sm:w-32">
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
      {sortedCategories.length === 0 ? (
        <p className="mt-5 text-ink-muted">No menu categories yet.</p>
      ) : (
        <ul className="mt-5 divide-y divide-line">
          {sortedCategories.map((category, index) => {
            const count = itemCountByCategory.get(category.id) ?? 0
            const otherCategories = sortedCategories.filter((entry) => entry.id !== category.id)
            return (
            <li className="py-4" key={category.id}>
              {editingId === category.id ? (
                <form
                  className="flex flex-wrap items-end gap-3"
                  onSubmit={(event) => saveEdit(event, category.id)}
                >
                  <label className="min-w-44 flex-1 text-sm">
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
                  <Button type="button" variant="ghost" onClick={() => setEditingId(null)}>Cancel</Button>
                </form>
              ) : (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="min-w-0">
                      <p className="break-words font-semibold">{category.name}</p>
                      <p className="text-sm text-ink-muted">
                        Order {category.display_order} · {category.is_active ? 'Active' : 'Inactive'} · {count}{' '}
                        {count === 1 ? 'item' : 'items'}
                      </p>
                    </div>
                    {canManage ? (
                      <div className="flex flex-wrap gap-2">
                        <Button
                          variant="ghost"
                          className="min-h-9 px-2.5 py-1 text-xs"
                          aria-label={`Move ${category.name} up`}
                          disabled={disabled || index === 0}
                          onClick={() => moveCategory(index, -1)}
                        >
                          ↑
                        </Button>
                        <Button
                          variant="ghost"
                          className="min-h-9 px-2.5 py-1 text-xs"
                          aria-label={`Move ${category.name} down`}
                          disabled={disabled || index === sortedCategories.length - 1}
                          onClick={() => moveCategory(index, 1)}
                        >
                          ↓
                        </Button>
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
                          onClick={() => beginDelete(category)}
                        >
                          Delete
                        </Button>
                      </div>
                    ) : null}
                  </div>
                  {deletingCategoryId === category.id && canManage ? (
                    <div className="mt-3 space-y-3 rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950">
                      {count > 0 ? (
                        <>
                          <p className="font-medium">
                            {category.name} has {count} {count === 1 ? 'item' : 'items'}. Choose where to move them before deleting this category:
                          </p>
                          <label className="block text-xs font-semibold">
                            Reassign items to
                            <select
                              className="mt-1 w-full rounded-lg border border-amber-300 bg-card px-3 py-2 text-sm text-ink"
                              value={reassignTarget}
                              onChange={(event) => setReassignTarget(event.target.value)}
                              disabled={disabled}
                            >
                              {otherCategories.map((entry) => (
                                <option key={entry.id} value={entry.id}>
                                  {entry.name}
                                </option>
                              ))}
                              <option value="uncategorized">Uncategorized</option>
                            </select>
                          </label>
                          <div className="flex flex-wrap gap-2">
                            <Button
                              disabled={disabled}
                              onClick={() =>
                                onDelete(
                                  category.id,
                                  reassignTarget === 'uncategorized'
                                    ? { uncategorizeItems: true }
                                    : { reassignToCategoryId: reassignTarget },
                                  () => setDeletingCategoryId(null),
                                )
                              }
                            >
                              Move items &amp; delete
                            </Button>
                            <Button
                              variant="ghost"
                              disabled={disabled}
                              onClick={() => setDeletingCategoryId(null)}
                            >
                              Cancel
                            </Button>
                          </div>
                        </>
                      ) : (
                        <>
                          <p className="font-medium">
                            Delete empty category {category.name}?
                          </p>
                          <div className="flex flex-wrap gap-2">
                            <Button
                              disabled={disabled}
                              onClick={() =>
                                onDelete(category.id, undefined, () => setDeletingCategoryId(null))
                              }
                            >
                              Confirm delete
                            </Button>
                            <Button
                              variant="ghost"
                              disabled={disabled}
                              onClick={() => setDeletingCategoryId(null)}
                            >
                              Cancel
                            </Button>
                          </div>
                        </>
                      )}
                    </div>
                  ) : null}
                </>
              )}
            </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}

function MenuItemForm({
  restaurantId,
  item,
  categories,
  disabled,
  onSave,
  onCancel,
}: {
  restaurantId: string
  item?: RestaurantMenuItem
  categories: MenuCategory[]
  disabled: boolean
  onSave: (
    changes: RestaurantMenuItemCreate & { is_available?: boolean },
    onSuccess: () => void,
  ) => Promise<void>
  onCancel?: () => void
}) {
  const [name, setName] = useState(item?.name ?? '')
  const [description, setDescription] = useState(item?.description ?? '')
  const [price, setPrice] = useState(item?.price ?? '')
  const [imageUrl, setImageUrl] = useState(item?.image_url ?? '')
  const [categoryId, setCategoryId] = useState(item?.category_id ?? '')
  const [isAvailable, setIsAvailable] = useState(item?.is_available ?? false)
  const [selectedFile, setSelectedFile] = useState<File | null>(null)
  const [previewUrl, setPreviewUrl] = useState<string | null>(null)
  const [imageError, setImageError] = useState<string | null>(null)
  const [uploadingImage, setUploadingImage] = useState(false)

  useEffect(() => {
    return () => {
      if (previewUrl) {
        URL.revokeObjectURL(previewUrl)
      }
    }
  }, [previewUrl])

  const selectedCategoryName =
    categories.find((category) => category.id === categoryId)?.name ?? null

  function clearSelectedFile() {
    if (previewUrl) {
      URL.revokeObjectURL(previewUrl)
    }
    setPreviewUrl(null)
    setSelectedFile(null)
  }

  function handleFileChange(event: ChangeEvent<HTMLInputElement>) {
    setImageError(null)
    const file = event.target.files?.[0] ?? null
    event.target.value = ''
    if (!file) {
      return
    }
    if (!ALLOWED_MENU_IMAGE_MIME_TYPES.includes(file.type as (typeof ALLOWED_MENU_IMAGE_MIME_TYPES)[number])) {
      setImageError('Please select a JPEG, PNG, or WebP image.')
      return
    }
    if (file.size <= 0 || file.size > MAX_MENU_IMAGE_UPLOAD_BYTES) {
      setImageError('Image file must be between 1 byte and 2 MB.')
      return
    }
    if (previewUrl) {
      URL.revokeObjectURL(previewUrl)
    }
    setSelectedFile(file)
    setPreviewUrl(URL.createObjectURL(file))
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setImageError(null)
    let resolvedImageUrl: string | null = imageUrl.trim() || null
    let uploadedObjectPath: string | null = null

    if (selectedFile) {
      setUploadingImage(true)
      try {
        const uploaded = await uploadRestaurantMenuImage(restaurantId, selectedFile)
        resolvedImageUrl = uploaded.image_url
        uploadedObjectPath = uploaded.object_path
      } catch (error) {
        setUploadingImage(false)
        setImageError(
          error instanceof Error ? error.message : 'Image upload failed. Please try again.',
        )
        return
      }
      setUploadingImage(false)
    }

    try {
      await onSave(
        {
          name: name.trim(),
          description: description.trim() || null,
          price: price.trim(),
          image_url: resolvedImageUrl,
          category_id: categoryId || null,
          ...(item ? { is_available: isAvailable } : {}),
        },
        () => {
          clearSelectedFile()
          if (!item) {
            setName('')
            setDescription('')
            setPrice('')
            setImageUrl('')
            setCategoryId('')
          }
        },
      )
    } catch {
      if (uploadedObjectPath) {
        void deleteUnusedRestaurantMenuImage(restaurantId, uploadedObjectPath).catch(() => {})
      }
    }
  }

  const busy = disabled || uploadingImage
  const hasCustomOrPendingImage = Boolean(
    previewUrl || (imageUrl.trim() && !isBundledDefaultMenuImage(imageUrl)),
  )

  return (
    <form className="grid gap-3 sm:grid-cols-2" onSubmit={(event) => void submit(event)}>
      <label className="text-sm font-medium">
        Item name
        <input
          className="mt-1 w-full rounded-lg border border-line bg-paper px-3 py-2"
          value={name}
          onChange={(event) => setName(event.target.value)}
          maxLength={200}
          required
          disabled={busy}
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
          disabled={busy}
        />
      </label>
      <label className="text-sm font-medium sm:col-span-2">
        Description
        <textarea
          className="mt-1 w-full rounded-lg border border-line bg-paper px-3 py-2"
          value={description}
          onChange={(event) => setDescription(event.target.value)}
          rows={2}
          disabled={busy}
        />
      </label>
      <label className="text-sm font-medium">
        Category
        <select
          className="mt-1 w-full rounded-lg border border-line bg-paper px-3 py-2"
          value={categoryId}
          onChange={(event) => setCategoryId(event.target.value)}
          disabled={busy}
        >
          <option value="">Uncategorized</option>
          {categories.map((category) => (
            <option key={category.id} value={category.id}>
              {category.name}{category.is_active ? '' : ' (inactive)'}
            </option>
          ))}
        </select>
      </label>
      {item ? (
        <label className="flex items-center gap-2.5 self-end rounded-lg border border-line bg-paper px-3 py-2.5 text-sm font-medium">
          <input
            type="checkbox"
            checked={isAvailable}
            onChange={(event) => setIsAvailable(event.target.checked)}
            disabled={busy}
          />
          In Stock (visible &amp; orderable)
        </label>
      ) : null}
      <div className="space-y-2 sm:col-span-2">
        <div className="flex flex-wrap items-center gap-4 rounded-xl border border-line bg-paper p-3">
          <ItemThumbnail
            imageUrl={previewUrl ?? (imageUrl.trim() || null)}
            categoryName={selectedCategoryName}
            itemName={name}
          />
          <div className="min-w-0 flex-1 space-y-2">
            <label className="block text-sm font-medium">
              Item photo (optional, JPEG/PNG/WebP max 2 MB)
              <input
                className="mt-1 block w-full text-xs text-ink-muted file:mr-3 file:rounded-full file:border file:border-line file:bg-card file:px-3 file:py-1.5 file:text-xs file:font-semibold file:text-ink hover:file:border-ink/40"
                type="file"
                accept="image/jpeg,image/png,image/webp"
                onChange={handleFileChange}
                disabled={busy}
              />
            </label>
            <div className="flex flex-wrap items-center gap-2">
              {hasCustomOrPendingImage ? (
                <Button
                  type="button"
                  variant="ghost"
                  className="px-3 py-1.5 text-xs"
                  disabled={busy}
                  onClick={() => {
                    clearSelectedFile()
                    setImageUrl('')
                  }}
                >
                  Remove photo (use default)
                </Button>
              ) : (
                <span className="text-xs text-ink-muted">
                  A matching default image is automatically assigned if no photo is uploaded.
                </span>
              )}
            </div>
            {imageError ? (
              <p className="text-xs text-red-700" role="alert">
                {imageError}
              </p>
            ) : null}
          </div>
        </div>
        <label className="block text-xs font-medium text-ink-muted">
          Or paste image URL (optional)
          <input
            className="mt-1 w-full rounded-lg border border-line bg-paper px-3 py-2 text-sm text-ink"
            type="text"
            placeholder="https://… or leave blank for automatic default"
            value={imageUrl}
            onChange={(event) => {
              clearSelectedFile()
              setImageUrl(event.target.value)
            }}
            disabled={busy}
          />
        </label>
      </div>
      <div className="flex gap-2 sm:col-span-2">
        <Button type="submit" disabled={busy}>
          {uploadingImage ? 'Uploading photo…' : 'Save item'}
        </Button>
        {onCancel ? (
          <Button variant="ghost" disabled={busy} onClick={onCancel}>Cancel</Button>
        ) : null}
      </div>
    </form>
  )
}

function MenuItemManager({
  restaurantId,
  items,
  categories,
  canManage,
  disabled,
  onCreate,
  onUpdate,
  onDelete,
  onAvailability,
}: {
  restaurantId: string
  items: RestaurantMenuItem[]
  categories: MenuCategory[]
  canManage: boolean
  disabled: boolean
  onCreate: (
    item: RestaurantMenuItemCreate,
    onSuccess: () => void,
  ) => Promise<void>
  onUpdate: (
    itemId: string,
    changes: RestaurantMenuItemUpdate,
    onSuccess: () => void,
  ) => Promise<void>
  onDelete: (itemId: string) => void
  onAvailability: (itemId: string, isAvailable: boolean) => void
}) {
  const [editingId, setEditingId] = useState<string | null>(null)
  const [confirmingDeleteId, setConfirmingDeleteId] = useState<string | null>(null)
  const [selectedCategoryFilter, setSelectedCategoryFilter] = useState<string>('all')
  const [itemSearch, setItemSearch] = useState('')

  const sortedCategories = useMemo(
    () =>
      [...categories].sort(
        (a, b) => a.display_order - b.display_order || a.name.localeCompare(b.name),
      ),
    [categories],
  )
  const uncategorizedCount = useMemo(
    () => items.filter((item) => !item.category_id).length,
    [items],
  )
  const normalizedSearch = itemSearch.trim().toLowerCase()
  const filteredItems = useMemo(() => {
    return items.filter((item) => {
      if (selectedCategoryFilter === 'uncategorized' && item.category_id !== null) {
        return false
      }
      if (
        selectedCategoryFilter !== 'all' &&
        selectedCategoryFilter !== 'uncategorized' &&
        item.category_id !== selectedCategoryFilter
      ) {
        return false
      }
      if (!normalizedSearch) {
        return true
      }
      return `${item.name} ${item.description ?? ''}`.toLowerCase().includes(normalizedSearch)
    })
  }, [items, normalizedSearch, selectedCategoryFilter])

  return (
    <section
      id="availability"
      className="mt-8 scroll-mt-28 rounded-2xl border border-line bg-card p-4 sm:p-6"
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
            restaurantId={restaurantId}
            categories={sortedCategories}
            disabled={disabled}
            onSave={onCreate}
          />
        </div>
      ) : null}
      {items.length > 0 ? (
        <div className="mt-5 space-y-3 border-b border-line pb-4">
          <div
            className="flex flex-wrap gap-2"
            role="group"
            aria-label="Filter vendor menu items by category"
          >
            <Button
              variant={selectedCategoryFilter === 'all' ? 'primary' : 'ghost'}
              className="min-h-9 px-3 py-1.5 text-xs"
              onClick={() => setSelectedCategoryFilter('all')}
            >
              All items ({items.length})
            </Button>
            {sortedCategories.map((category) => {
              const count = items.filter((entry) => entry.category_id === category.id).length
              return (
                <Button
                  key={category.id}
                  variant={selectedCategoryFilter === category.id ? 'primary' : 'ghost'}
                  className="min-h-9 px-3 py-1.5 text-xs"
                  onClick={() => setSelectedCategoryFilter(category.id)}
                >
                  {category.name} ({count})
                </Button>
              )
            })}
            {uncategorizedCount > 0 ? (
              <Button
                variant={selectedCategoryFilter === 'uncategorized' ? 'primary' : 'ghost'}
                className="min-h-9 px-3 py-1.5 text-xs"
                onClick={() => setSelectedCategoryFilter('uncategorized')}
              >
                Uncategorized ({uncategorizedCount})
              </Button>
            ) : null}
          </div>
          <label className="block max-w-sm">
            <span className="sr-only">Search vendor menu items</span>
            <input
              type="search"
              placeholder="Search your menu items…"
              value={itemSearch}
              onChange={(event) => setItemSearch(event.target.value)}
              className="w-full rounded-full border border-line bg-paper px-4 py-2 text-sm text-ink placeholder:text-ink-muted"
            />
          </label>
        </div>
      ) : null}
      {items.length === 0 ? (
        <p className="mt-5 text-ink-muted">No menu items yet.</p>
      ) : filteredItems.length === 0 ? (
        <p className="mt-5 text-sm text-ink-muted">
          No menu items match the selected category or search filter.
        </p>
      ) : (
        <ul className="divide-y divide-line">
          {filteredItems.map((item) => {
            const categoryName =
              categories.find((category) => category.id === item.category_id)?.name ??
              'Uncategorized'
            return (
              <li
                className={`py-5 transition ${
                  item.is_available ? '' : 'rounded-xl bg-paper/70 px-3 opacity-80'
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
                        item.is_available,
                      ])}
                      restaurantId={restaurantId}
                      item={item}
                      categories={sortedCategories}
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
                  <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between sm:gap-4">
                    <div className="flex min-w-0 flex-1 items-start gap-3 sm:gap-4">
                      <ItemThumbnail
                        imageUrl={item.image_url}
                        categoryName={categoryName}
                        itemName={item.name}
                      />
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <h3 className="break-words font-semibold">{item.name}</h3>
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
                          <p className="mt-1 break-words text-sm text-ink-muted">{item.description}</p>
                        ) : null}
                        <p className="mt-1 text-sm font-medium tabular-nums">₹{item.price}</p>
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
                            onClick={() => {
                              setConfirmingDeleteId(null)
                              setEditingId(item.id)
                            }}
                          >
                            Edit
                          </Button>
                          {confirmingDeleteId === item.id ? (
                            <>
                              <Button
                                variant="secondary"
                                disabled={disabled}
                                onClick={() => {
                                  setConfirmingDeleteId(null)
                                  onDelete(item.id)
                                }}
                              >
                                Confirm delete
                              </Button>
                              <Button
                                variant="ghost"
                                disabled={disabled}
                                onClick={() => setConfirmingDeleteId(null)}
                              >
                                Cancel
                              </Button>
                            </>
                          ) : (
                            <Button
                              variant="ghost"
                              disabled={disabled}
                              onClick={() => setConfirmingDeleteId(item.id)}
                            >
                              Delete
                            </Button>
                          )}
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
  const [showProfileSection, setShowProfileSection] = useState(false)
  const [fssaiMode, setFssaiMode] = useState<FssaiMode>('fssai_number')
  const [fssaiNumber, setFssaiNumber] = useState('')
  const [fssaiHolderName, setFssaiHolderName] = useState('')
  const [fssaiSaving, setFssaiSaving] = useState(false)
  const [fssaiMessage, setFssaiMessage] = useState<string | null>(null)
  const [fssaiError, setFssaiError] = useState<string | null>(null)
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
          return deleteRestaurantCategory(restaurantId, operation.categoryId, {
            reassignToCategoryId: operation.reassignToCategoryId,
            uncategorizeItems: operation.uncategorizeItems,
          })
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
    onSuccess: (result, operation) => {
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
        queryClient.setQueryData(
          ['restaurant', userId, restaurantId],
          result,
        )
        void queryClient.invalidateQueries({ queryKey: ['restaurant', userId, restaurantId] })
        void queryClient.invalidateQueries({ queryKey: ['restaurants', userId, 'mine'] })
        void queryClient.invalidateQueries({ queryKey: ['public-restaurants'] })
        void queryClient.invalidateQueries({ queryKey: ['public-restaurant'] })
        return
      }

      if (operation.kind === 'category-create') {
        const createdCategory = result as MenuCategory
        queryClient.setQueryData<MenuCategory[]>(
          ['restaurant', userId, restaurantId, 'categories'],
          (current) => (current ? [...current, createdCategory] : [createdCategory]),
        )
      } else if (operation.kind === 'category-update') {
        const updatedCategory = result as MenuCategory
        queryClient.setQueryData<MenuCategory[]>(
          ['restaurant', userId, restaurantId, 'categories'],
          (current) =>
            current?.map((entry) =>
              entry.id === updatedCategory.id ? updatedCategory : entry,
            ) ?? [updatedCategory],
        )
      }

      if (
        operation.kind === 'category-create' ||
        operation.kind === 'category-update' ||
        operation.kind === 'category-delete'
      ) {
        void queryClient.invalidateQueries({
          queryKey: ['restaurant', userId, restaurantId, 'categories'],
        })
        void queryClient.invalidateQueries({
          queryKey: ['restaurant', userId, restaurantId, 'items'],
        })
        void queryClient.invalidateQueries({ queryKey: ['public-restaurant'] })
        return
      }

      if (operation.kind === 'item-create') {
        const createdItem = result as RestaurantMenuItem
        queryClient.setQueryData<RestaurantMenuItem[]>(
          ['restaurant', userId, restaurantId, 'items'],
          (current) => (current ? [...current, createdItem] : [createdItem]),
        )
      } else if (operation.kind === 'item-update') {
        const updatedItem = result as RestaurantMenuItem
        queryClient.setQueryData<RestaurantMenuItem[]>(
          ['restaurant', userId, restaurantId, 'items'],
          (current) =>
            current?.map((entry) =>
              entry.id === updatedItem.id ? updatedItem : entry,
            ) ?? [updatedItem],
        )
      } else if (operation.kind === 'item-delete') {
        queryClient.setQueryData<RestaurantMenuItem[]>(
          ['restaurant', userId, restaurantId, 'items'],
          (current) =>
            current?.filter((entry) => entry.id !== operation.itemId) ?? [],
        )
      }

      void queryClient.invalidateQueries({
        queryKey: ['restaurant', userId, restaurantId, 'items'],
      })
      void queryClient.invalidateQueries({ queryKey: ['public-restaurant'] })
    },
  })

  async function runAsync(
    operation: Operation,
    message: string,
    onSuccess?: () => void,
  ): Promise<void> {
    if (mutation.isPending) {
      return
    }
    setSuccess(null)
    await mutation.mutateAsync(operation)
    setSuccess(message)
    onSuccess?.()
  }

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
              <Button
                type="button"
                variant={showProfileSection ? 'secondary' : 'ghost'}
                aria-expanded={showProfileSection}
                onClick={() => setShowProfileSection((current) => !current)}
              >
                Restaurant profile &amp; hours
              </Button>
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
            {showProfileSection ? (
              membership.role === 'owner' || membership.role === 'manager' ? (
                <RestaurantProfileForm
                  key={JSON.stringify([
                    restaurantQuery.data.id,
                    restaurantQuery.data.updated_at,
                    restaurantQuery.data.name,
                    restaurantQuery.data.description,
                    restaurantQuery.data.address,
                    restaurantQuery.data.phone,
                    restaurantQuery.data.is_closed,
                    restaurantQuery.data.opening_time,
                    restaurantQuery.data.closing_time,
                    restaurantQuery.data.closed_days,
                  ])}
                  restaurant={restaurantQuery.data}
                  canEditName={membership.role === 'owner'}
                  disabled={mutation.isPending}
                  onSave={(changes) =>
                    run({ kind: 'profile', changes }, 'Profile saved.', () =>
                      setShowProfileSection(false),
                    )
                  }
                />
              ) : (
                <section className="mt-8 rounded-2xl border border-line bg-card p-6">
                  <h2 className="font-display text-2xl font-semibold">Restaurant profile</h2>
                  <p className="mt-4">{restaurantQuery.data.description}</p>
                  <p className="mt-2 text-sm text-ink-muted">{restaurantQuery.data.address}</p>
                  <p className="mt-1 text-sm text-ink-muted">{restaurantQuery.data.phone}</p>
                  <p className="mt-2 text-xs text-ink-muted">Slug: {restaurantQuery.data.slug}</p>
                </section>
              )
            ) : null}
            {categoriesQuery.isPending || itemsQuery.isPending ? (
              <ManagementSkeleton label="Loading menu…" />
            ) : categoriesQuery.data && itemsQuery.data ? (
              <>
                <CategoryManager
                  categories={categoriesQuery.data}
                  items={itemsQuery.data}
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
                  onDelete={(categoryId, options, onSuccess) =>
                    run(
                      {
                        kind: 'category-delete',
                        categoryId,
                        reassignToCategoryId: options?.reassignToCategoryId,
                        uncategorizeItems: options?.uncategorizeItems,
                      },
                      'Category deleted.',
                      onSuccess,
                    )
                  }
                />
                <MenuItemManager
                  restaurantId={restaurantId}
                  items={itemsQuery.data}
                  categories={categoriesQuery.data}
                  canManage={membership.role !== 'staff'}
                  disabled={mutation.isPending}
                  onCreate={(item, onSuccess) =>
                    runAsync(
                      { kind: 'item-create', item },
                      'Menu item created.',
                      onSuccess,
                    )
                  }
                  onUpdate={(itemId, changes, onSuccess) =>
                    runAsync(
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
            {membership.role === 'owner' ? (
              <section className="mt-8 rounded-2xl border border-line bg-card p-6 space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h2 className="font-display text-xl font-semibold">FSSAI Verification</h2>
                    <p className="text-xs text-ink-muted">
                      Status: <span className="font-semibold text-ink">{restaurantQuery.data.fssai_status ?? 'not_started'}</span>
                      {restaurantQuery.data.fssai_number ? ` · #${restaurantQuery.data.fssai_number}` : ''}
                    </p>
                  </div>
                </div>
                {fssaiMessage ? (
                  <p className="text-sm text-sage" role="status">{fssaiMessage}</p>
                ) : null}
                {fssaiError ? (
                  <p className="text-sm text-red-700" role="alert">{fssaiError}</p>
                ) : null}
                <div className="grid gap-3 sm:grid-cols-2">
                  <label className="block text-sm">
                    <span className="font-medium">FSSAI option</span>
                    <select
                      aria-label="Approved vendor FSSAI option"
                      className="mt-1 w-full rounded-xl border border-line bg-paper px-3 py-2 text-sm"
                      value={fssaiMode}
                      onChange={(e) => setFssaiMode(e.target.value as FssaiMode)}
                    >
                      <option value="fssai_number">14-digit FSSAI number + certificate</option>
                      <option value="street_vending_cert">Street vending certificate</option>
                      <option value="help_apply">Help me apply for FSSAI</option>
                    </select>
                  </label>
                  {fssaiMode === 'fssai_number' ? (
                    <label className="block text-sm">
                      <span className="font-medium">14-digit FSSAI number</span>
                      <input
                        className="mt-1 w-full rounded-xl border border-line bg-paper px-3 py-2 text-sm"
                        value={fssaiNumber}
                        onChange={(e) => setFssaiNumber(e.target.value)}
                      />
                    </label>
                  ) : null}
                  {fssaiMode !== 'help_apply' ? (
                    <>
                      <label className="block text-sm">
                        <span className="font-medium">Certificate holder name</span>
                        <input
                          className="mt-1 w-full rounded-xl border border-line bg-paper px-3 py-2 text-sm"
                          value={fssaiHolderName}
                          onChange={(e) => setFssaiHolderName(e.target.value)}
                        />
                      </label>
                      <label className="block text-sm">
                        <span className="font-medium">Certificate (PDF, JPG, PNG, max 5 MB)</span>
                        <input
                          type="file"
                          accept=".pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png"
                          className="mt-1 block w-full text-xs"
                          onChange={(e) => {
                            const file = e.target.files?.[0]
                            if (!file) return
                            setFssaiError(null)
                            setFssaiMessage(null)
                            setFssaiSaving(true)
                            void uploadApprovedVendorFssaiDocument(restaurantId, file)
                              .then(async () => {
                                setFssaiMessage('FSSAI document uploaded.')
                                await queryClient.invalidateQueries({
                                  queryKey: ['restaurant', userId, restaurantId],
                                })
                              })
                              .catch((err) => {
                                setFssaiError(
                                  err instanceof Error ? err.message : 'Document upload failed.',
                                )
                              })
                              .finally(() => setFssaiSaving(false))
                          }}
                        />
                      </label>
                    </>
                  ) : null}
                </div>
                <Button
                  type="button"
                  disabled={fssaiSaving}
                  onClick={() => {
                    setFssaiError(null)
                    setFssaiMessage(null)
                    setFssaiSaving(true)
                    void submitApprovedVendorFssai(restaurantId, {
                      fssai_mode: fssaiMode,
                      fssai_number:
                        fssaiMode === 'fssai_number' ? fssaiNumber.trim() || undefined : undefined,
                      fssai_holder_name: fssaiHolderName.trim() || undefined,
                    })
                      .then(async () => {
                        setFssaiMessage('FSSAI details submitted for admin verification.')
                        await queryClient.invalidateQueries({
                          queryKey: ['restaurant', userId, restaurantId],
                        })
                      })
                      .catch((err) => {
                        setFssaiError(
                          err instanceof Error ? err.message : 'Could not submit FSSAI details.',
                        )
                      })
                      .finally(() => setFssaiSaving(false))
                  }}
                >
                  {fssaiSaving ? 'Saving…' : 'Submit FSSAI for verification'}
                </Button>
              </section>
            ) : null}
          </>
        )}
      </Container>
    </AppShell>
  )
}
