import type { RemoteFile } from './api'

// Cache ordinary generated clips without buffering arbitrarily large videos.
export const MAX_LOCAL_VIDEO_BYTES = 64 * 1024 * 1024
const CACHE_NAME = 'selp-video-files-v1'
const MAX_FILES = 4

function keyOf(file: RemoteFile): string | null {
  if (file.kind !== 'video' || !file.cache_key || !file.version || file.size == null || file.size > MAX_LOCAL_VIDEO_BYTES) return null
  return `${window.location.origin}/__selp_video_cache__/${encodeURIComponent(file.cache_key)}/${encodeURIComponent(file.version)}`
}

export async function readVideoCache(file: RemoteFile): Promise<Blob | null> {
  const key = keyOf(file)
  if (!key || typeof caches === 'undefined') return null
  try {
    const cache = await caches.open(CACHE_NAME)
    const response = await cache.match(key)
    return response ? await response.blob() : null
  }
  catch { return null } // private mode / embedded browser / storage disabled
}

export async function saveVideoCache(file: RemoteFile, blob: Blob): Promise<boolean> {
  const key = keyOf(file)
  if (!key || blob.size > MAX_LOCAL_VIDEO_BYTES || typeof caches === 'undefined') return false
  try {
    const cache = await caches.open(CACHE_NAME)
    const sourcePrefix = key.slice(0, key.lastIndexOf('/') + 1)
    for (const entry of await cache.keys()) {
      if (entry.url.startsWith(sourcePrefix) && entry.url !== key) await cache.delete(entry)
    }
    const entries = await cache.keys()
    const stale = entries.filter(entry => entry.url !== key)
    // Free space before writing; otherwise quota could reject the new file
    // even though an old entry is eligible for eviction.
    while (stale.length + 1 > MAX_FILES) await cache.delete(stale.shift()!)
    await cache.put(key, new Response(blob, { headers: { 'Content-Type': blob.type || 'video/mp4' } }))
    return true
  } catch { return false } // playback/saving still use the in-memory Blob
}
