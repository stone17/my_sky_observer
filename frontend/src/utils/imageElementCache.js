// Shared, bounded <img> element cache for canvas renderers (Sky Map).
//
// - LRU-bounded so cache-busted (?t=...) and revoked blob: URLs cannot grow it forever.
// - Load callbacks notify subscribers instead of capturing a component instance, so an
//   unmounted Sky Map is not kept alive, and a re-opened map still redraws when an
//   image that started loading earlier finishes.

const MAX_ENTRIES = 300;
const cache = new Map(); // url -> { img, status: 'loading' | 'ready' | 'error' }
const listeners = new Set();
let inflight = 0;

const notify = () => {
    for (const fn of listeners) {
        try {
            fn();
        } catch (err) {
            console.error('Image cache listener failed:', err);
        }
    }
};

const evictIfNeeded = () => {
    if (cache.size <= MAX_ENTRIES) return;
    for (const [url, rec] of cache) {
        if (cache.size <= MAX_ENTRIES) break;
        if (rec.status === 'loading') continue;
        cache.delete(url);
    }
};

/** Subscribe to "an image finished loading"; returns the unsubscribe function. */
export const onImageCacheChange = (fn) => {
    listeners.add(fn);
    return () => listeners.delete(fn);
};

/**
 * Returns the decoded image when ready, otherwise null (and starts loading it when
 * allowed and fewer than `maxConcurrent` loads are in flight).
 */
export const getCachedImage = (url, allowQueue = true, maxConcurrent = 6) => {
    if (!url) return null;
    const existing = cache.get(url);
    if (existing) {
        // Refresh LRU position.
        cache.delete(url);
        cache.set(url, existing);
        return existing.status === 'ready' ? existing.img : null;
    }
    if (!allowQueue || inflight >= maxConcurrent) return null;

    const img = new Image();
    img.decoding = 'async';
    const record = { img, status: 'loading' };
    cache.set(url, record);
    inflight++;
    const finish = (status) => {
        inflight = Math.max(0, inflight - 1);
        record.status = status;
        img.onload = null;
        img.onerror = null;
        evictIfNeeded();
        notify();
    };
    img.onload = () => finish('ready');
    img.onerror = () => finish('error');
    img.src = url;
    evictIfNeeded();
    return null;
};

/** Drop a URL (e.g. a revoked blob: URL). */
export const forgetCachedImage = (url) => {
    cache.delete(url);
};

export const imageCacheSize = () => cache.size;
