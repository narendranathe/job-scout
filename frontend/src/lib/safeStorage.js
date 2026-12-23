/**
 * Browser storage that never throws.
 *
 * A browser can block storage (private mode, a cookie setting), refuse a
 * write when it is full, or throw just from looking at `localStorage`. None
 * of that should break the page, so every call here is wrapped. A failed
 * read gives null and a failed write is ignored.
 */

/** The browser's localStorage, or null when it is missing or blocked. */
export function defaultStorage() {
  try {
    return globalThis.localStorage || null
  } catch {
    return null
  }
}

export function readItem(storage, key) {
  try {
    const value = storage ? storage.getItem(key) : null
    return value == null ? null : value
  } catch {
    return null
  }
}

export function writeItem(storage, key, value) {
  try {
    if (storage) storage.setItem(key, String(value))
  } catch {
    /* a blocked or full storage is not an error for the page */
  }
}

export function removeItem(storage, key) {
  try {
    if (storage) storage.removeItem(key)
  } catch {
    /* same as above */
  }
}
