// Mipmap cache for user sky photos drawn on the sky canvas.
//
// Canvas 2D has no mipmapping: drawing a 2048-6000 px photo into a 40 px quad
// resamples the full bitmap on every frame. This cache keeps power-of-two
// downscaled copies (long side 64..2048 px) and hands the renderer the smallest
// copy that still covers the on-screen size, so per-frame cost scales with the
// pixels actually shown instead of the source resolution.

const MIN_LEVEL_PX = 64;
const MAX_LEVEL_PX = 2048;
const MAX_LEVEL_BUILDS_PER_FRAME = 2;
const LEVEL_BUDGET_BYTES = 256 * 1024 * 1024;

const entries = new Map(); // url -> { status, img, srcW, srcH, levels: Map<levelPx, level> }
let frameStamp = 0;
let buildsThisFrame = 0;
let totalLevelBytes = 0;

/**
 * Pick the mip level (long-side px) for a photo drawn `targetPx` device pixels wide.
 * Returns 0 when the source image itself should be drawn.
 */
export const pickMipLevelPx = (targetPx, srcMaxPx) => {
    const want = Math.max(MIN_LEVEL_PX, Number(targetPx) || 0);
    if (want > MAX_LEVEL_PX) return 0;
    const levelPx = 2 ** Math.ceil(Math.log2(want));
    return levelPx >= srcMaxPx ? 0 : levelPx;
};

/** Call once at the start of each rendered frame. */
export const beginUserPhotoFrame = () => {
    frameStamp++;
    buildsThisFrame = 0;
};

const evictLevelsOverBudget = () => {
    if (totalLevelBytes <= LEVEL_BUDGET_BYTES) return;
    const candidates = [];
    for (const entry of entries.values()) {
        for (const [levelPx, level] of entry.levels) {
            if (level.lastUsed !== frameStamp) candidates.push({ entry, levelPx, level });
        }
    }
    candidates.sort((a, b) => a.level.lastUsed - b.level.lastUsed);
    for (const cand of candidates) {
        if (totalLevelBytes <= LEVEL_BUDGET_BYTES) break;
        cand.entry.levels.delete(cand.levelPx);
        totalLevelBytes -= cand.level.bytes;
        cand.level.canvas.width = 0;
        cand.level.canvas.height = 0;
    }
};

const dropEntry = (url, entry) => {
    for (const level of entry.levels.values()) {
        totalLevelBytes -= level.bytes;
        level.canvas.width = 0;
        level.canvas.height = 0;
    }
    entry.levels.clear();
    entry.img = null;
    entries.delete(url);
};

const buildLevel = (entry, levelPx) => {
    const scale = levelPx / Math.max(entry.srcW, entry.srcH);
    const w = Math.max(1, Math.round(entry.srcW * scale));
    const h = Math.max(1, Math.round(entry.srcH * scale));

    // Downscale from the nearest larger level when it is at most 4x bigger (cheaper, same
    // quality with high smoothing); otherwise from the source image.
    let src = entry.img;
    for (let px = levelPx * 2; px <= levelPx * 4; px *= 2) {
        const larger = entry.levels.get(px);
        if (larger) {
            src = larger.canvas;
            break;
        }
    }

    const canvas = document.createElement('canvas');
    canvas.width = w;
    canvas.height = h;
    const lctx = canvas.getContext('2d', { alpha: true });
    lctx.imageSmoothingEnabled = true;
    lctx.imageSmoothingQuality = 'high';
    lctx.drawImage(src, 0, 0, w, h);

    const level = { canvas, bytes: w * h * 4, lastUsed: frameStamp };
    entry.levels.set(levelPx, level);
    totalLevelBytes += level.bytes;
    evictLevelsOverBudget();
    return level;
};

const nearestExistingLevel = (entry, levelPx) => {
    let best = null;
    let bestDist = Infinity;
    for (const [px, level] of entry.levels) {
        const dist = Math.abs(Math.log2(px / levelPx));
        if (dist < bestDist) {
            bestDist = dist;
            best = level;
        }
    }
    return best;
};

const startLoad = (url, onReady) => {
    const img = new Image();
    const entry = { status: 'loading', img, srcW: 0, srcH: 0, levels: new Map() };
    entries.set(url, entry);

    const markReady = () => {
        if (entries.get(url) !== entry) return;
        entry.srcW = img.naturalWidth;
        entry.srcH = img.naturalHeight;
        entry.status = entry.srcW > 0 && entry.srcH > 0 ? 'ready' : 'error';
        onReady();
    };
    img.onload = () => {
        // decode() moves JPEG/WebP decoding off the main thread before the first draw.
        img.decode().then(markReady, markReady);
    };
    img.onerror = () => {
        if (entries.get(url) !== entry) return;
        console.error(`Failed to load user sky photo: ${url}`);
        entry.status = 'error';
        onReady();
    };
    img.src = url;
};

/**
 * Return a drawable (canvas or image) for `url` sized for `targetDevicePx`, or null while
 * loading. `onReady` is called when a later frame could show more (load finished or a
 * mip build was deferred).
 */
export const getUserPhotoDrawable = (url, targetDevicePx, onReady) => {
    if (!url) return null;
    const entry = entries.get(url);
    if (!entry) {
        startLoad(url, onReady);
        return null;
    }
    if (entry.status !== 'ready') return null;

    const levelPx = pickMipLevelPx(targetDevicePx, Math.max(entry.srcW, entry.srcH));
    if (levelPx === 0) return entry.img;

    let level = entry.levels.get(levelPx);
    if (!level) {
        if (buildsThisFrame < MAX_LEVEL_BUILDS_PER_FRAME) {
            buildsThisFrame++;
            level = buildLevel(entry, levelPx);
        } else {
            onReady();
            level = nearestExistingLevel(entry, levelPx);
            if (!level) return null;
        }
    }
    level.lastUsed = frameStamp;
    return level.canvas;
};

/** Release cached photos whose URL is no longer in use (folder change, blob URLs revoked). */
export const pruneUserPhotoCache = (activeUrls) => {
    const keep = new Set(activeUrls);
    for (const [url, entry] of entries) {
        if (!keep.has(url)) dropEntry(url, entry);
    }
};
