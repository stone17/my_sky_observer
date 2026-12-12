import { ref, shallowRef, watch, computed } from 'vue';
import { makeTangentBasis } from './skyAtlas.js';
import { forgetCachedImage } from './imageElementCache.js';
import { getSkyPatchId } from './skyPatches.js';
import { DEG2RAD, RAD2DEG, wrapRaDeg } from './observingTime.js';
import { computeSensorFov } from './fov.js';
import { locateInSkyView } from './skyViewOptions.js';
import { pushErrorToast, pushToast } from './toast.js';

const STORAGE_KEYS = {
    showUserImages: 'sky_observer_show_user_images_v1',
    userImagesOpacity: 'sky_observer_user_images_opacity_v1',
    userImagesBlendMode: 'sky_observer_user_images_blend_v1',
    showUserImageBorders: 'sky_observer_user_images_borders_v1',
    targetPhotoBlend: 'sky_observer_target_photo_blend_v1',
    browserOverrides: 'sky_observer_user_images_browser_overrides_v1'
};

const readBool = (key, fallback) => {
    try {
        const raw = window.localStorage?.getItem(key);
        if (raw === '1') return true;
        if (raw === '0') return false;
    } catch {
        // Ignore storage errors
    }
    return fallback;
};

const readFloat = (key, fallback, minVal, maxVal) => {
    try {
        const raw = window.localStorage?.getItem(key);
        if (raw !== null) {
            const v = parseFloat(raw);
            if (Number.isFinite(v)) {
                return Math.max(minVal, Math.min(maxVal, v));
            }
        }
    } catch {
        // Ignore storage errors
    }
    return fallback;
};

const readBlendMode = () => {
    try {
        const raw = window.localStorage?.getItem(STORAGE_KEYS.userImagesBlendMode);
        if (raw === 'normal' || raw === 'screen') return raw;
    } catch {
        // Ignore storage errors
    }
    return 'normal';
};

export const showUserImages = ref(readBool(STORAGE_KEYS.showUserImages, true));
export const userImagesOpacity = ref(readFloat(STORAGE_KEYS.userImagesOpacity, 0.9, 0.05, 1.0));
export const userImagesBlendMode = ref(readBlendMode());
export const showUserImageBorders = ref(readBool(STORAGE_KEYS.showUserImageBorders, true));
// Target View cross-fade between the sky survey (0) and the user's own photo (1).
export const targetPhotoBlend = ref(readFloat(STORAGE_KEYS.targetPhotoBlend, 1.0, 0.0, 1.0));

// The photo manager is its own left-panel page ("photos" tab); LeftPanel listens for these events.
export const USER_PHOTOS_TAB = 'photos';
// Below this window width the left drawer covers the Sky View instead of sitting beside it.
const DRAWER_OVERLAY_MAX_WIDTH_PX = 1024;

export const openUserPhotosPage = () => {
    window.dispatchEvent(new CustomEvent('open-left-tab', { detail: USER_PHOTOS_TAB }));
};

// Close the Photos page when it would hide the Sky View (e.g. to locate or align a photo).
export const revealSkyViewFromUserPhotosPage = () => {
    if (window.innerWidth <= DRAWER_OVERLAY_MAX_WIDTH_PX) {
        window.dispatchEvent(new CustomEvent('close-left-tab', { detail: USER_PHOTOS_TAB }));
    }
};

export const userImagesFolder = ref('');
export const userImagesSourceMode = ref('local'); // 'local' | 'browser'
export const userSkyImages = shallowRef([]);
export const mappedUserSkyImages = shallowRef([]);
export const isLoadingUserImages = ref(false);
// { current, total } while a folder scan is running; null otherwise.
export const userImagesScanProgress = ref(null);
export const userImagesScanLabel = computed(() => {
    const p = userImagesScanProgress.value;
    return p && p.total > 0 ? `Scanning ${p.current} of ${p.total}…` : 'Scanning…';
});

// Server scans run inside one request, so their progress is polled separately.
// Browser-folder loads update userImagesScanProgress directly.
let scanProgressTimer = null;
const pollServerScanProgress = async () => {
    scanProgressTimer = null;
    try {
        const resp = await fetch('/api/user-images/scan-progress');
        if (resp.ok) {
            const data = await resp.json();
            if (isLoadingUserImages.value && data.active && data.total > 0) {
                userImagesScanProgress.value = { current: data.current, total: data.total };
            }
        }
    } catch {
        // Progress is cosmetic; ignore probe errors
    }
    if (isLoadingUserImages.value) {
        scanProgressTimer = setTimeout(pollServerScanProgress, 700);
    }
};
watch(isLoadingUserImages, (loading) => {
    if (scanProgressTimer) clearTimeout(scanProgressTimer);
    scanProgressTimer = null;
    if (loading) {
        scanProgressTimer = setTimeout(pollServerScanProgress, 400);
    } else {
        userImagesScanProgress.value = null;
    }
});
export const userImagesVersion = ref(0);

// --- Plate Solver Status & In-Flight Tracking ---
export const plateSolverStatus = ref({
    astap: { available: false, executable: '' },
    skyshot: { available: false, executable: '', index_path: '' },
    astrometry_net: { available: false, has_api_key: false, api_url: 'https://nova.astrometry.net' },
    config: {
        astap_path: '',
        skyshot_path: '',
        skyshot_index_path: '',
        astrometry_api_url: 'https://nova.astrometry.net',
        has_astrometry_api_key: false,
        timeout_sec: 120
    }
});
export const solvingImageIds = ref({}); // { [imageId]: 'astap' | 'skyshot' | 'astrometry_net' }

const SOLVER_LABELS = { astap: 'ASTAP', skyshot: 'Skyshot', astrometry_net: 'Astrometry.net' };
const SOLVED_SOURCE_TAGS = { astap: 'astap_solved', skyshot: 'skyshot_solved', astrometry_net: 'astrometry_solved' };
const SOLVED_SOURCES = new Set(Object.values(SOLVED_SOURCE_TAGS));

// --- Interactive Sky View Visual Alignment State ---
export const aligningPhotoId = ref(null);
export const aligningDraft = ref(null);
export const aligningPreparedGeometry = shallowRef(null);

watch(showUserImages, (val) => {
    try {
        window.localStorage?.setItem(STORAGE_KEYS.showUserImages, val ? '1' : '0');
    } catch {
        // Ignore
    }
    userImagesVersion.value++;
});

watch(userImagesOpacity, (val) => {
    const clamped = Math.max(0.05, Math.min(1.0, Number(val) || 0.9));
    try {
        window.localStorage?.setItem(STORAGE_KEYS.userImagesOpacity, String(clamped));
    } catch {
        // Ignore
    }
    userImagesVersion.value++;
});

watch(userImagesBlendMode, (mode) => {
    if (mode !== 'normal' && mode !== 'screen') return;
    try {
        window.localStorage?.setItem(STORAGE_KEYS.userImagesBlendMode, mode);
    } catch {
        // Ignore
    }
    userImagesVersion.value++;
});

watch(targetPhotoBlend, (val) => {
    const clamped = Math.max(0.0, Math.min(1.0, Number(val)));
    if (!Number.isFinite(clamped)) return;
    try {
        window.localStorage?.setItem(STORAGE_KEYS.targetPhotoBlend, String(clamped));
    } catch {
        // Ignore
    }
});

watch(showUserImageBorders, (val) => {
    try {
        window.localStorage?.setItem(STORAGE_KEYS.showUserImageBorders, val ? '1' : '0');
    } catch {
        // Ignore
    }
    userImagesVersion.value++;
});

let loadedOnce = false;
let fetchPromise = null;
const activeBlobUrls = new Set();
const browserFilesById = new Map();

const revokeActiveBlobUrls = () => {
    for (const url of activeBlobUrls) {
        try {
            URL.revokeObjectURL(url);
            forgetCachedImage(url);
        } catch {
            // Ignore revoke errors
        }
    }
    activeBlobUrls.clear();
    browserFilesById.clear();
};

const readBrowserOverrides = () => {
    try {
        const raw = window.localStorage?.getItem(STORAGE_KEYS.browserOverrides);
        if (raw) {
            const parsed = JSON.parse(raw);
            if (parsed && typeof parsed === 'object') return parsed;
        }
    } catch {
        // Ignore
    }
    return {};
};

const writeBrowserOverrides = (mapObj) => {
    try {
        window.localStorage?.setItem(STORAGE_KEYS.browserOverrides, JSON.stringify(mapObj));
    } catch {
        // Ignore
    }
};

/**
 * Precompute 3D celestial unit vectors for Center and 4 Edge Midpoints (L, R, Top, Bot)
 * so 60 FPS Canvas stereographic projection uses pure dot products with zero trig calls.
 */
export const prepareUserSkyImageGeometry = (rawItem) => {
    if (!rawItem || typeof rawItem !== 'object') return null;

    const ra = Number(rawItem.ra);
    const dec = Number(rawItem.dec);
    const fovW = Number(rawItem.fov_w);
    const fovH = Number(rawItem.fov_h);
    const rotDeg = Number(rawItem.rotation_deg) || 0.0;
    const flipX = Boolean(rawItem.flip_x);

    const hasValidGeometry =
        Boolean(rawItem.mapped) &&
        Number.isFinite(ra) &&
        Number.isFinite(dec) &&
        Number.isFinite(fovW) &&
        Number.isFinite(fovH) &&
        fovW > 0.001 &&
        fovH > 0.001;

    if (!hasValidGeometry) {
        return {
            ...rawItem,
            mapped: false,
            visible: rawItem.visible !== false
        };
    }

    const cleanRa = wrapRaDeg(ra);
    const cleanDec = Math.max(-89.9999, Math.min(89.9999, dec));
    const clampedW = Math.min(170.0, fovW);
    const clampedH = Math.min(170.0, fovH);
    const halfTanW = Math.tan(0.5 * clampedW * DEG2RAD);
    const halfTanH = Math.tan(0.5 * clampedH * DEG2RAD);

    const basis = makeTangentBasis(cleanRa, cleanDec);
    const th = rotDeg * DEG2RAD;
    const sinT = Math.sin(th);
    const cosT = Math.cos(th);

    // Image-Up tangent vector (PA = rotDeg East of Celestial North)
    const upX = sinT * basis.ex + cosT * basis.nx;
    const upY = sinT * basis.ey + cosT * basis.ny;
    const upZ = sinT * basis.ez + cosT * basis.nz;

    // Image-Left tangent vector (+90 deg East of Image-Up when unflipped; inverted when flipX)
    const parity = flipX ? -1.0 : 1.0;
    const leftX = parity * (cosT * basis.ex - sinT * basis.nx);
    const leftY = parity * (cosT * basis.ey - sinT * basis.ny);
    const leftZ = parity * (cosT * basis.ez - sinT * basis.nz);

    const invLR = 1.0 / Math.sqrt(1.0 + halfTanW * halfTanW);
    const invTB = 1.0 / Math.sqrt(1.0 + halfTanH * halfTanH);
    const radiusRad = Math.atan(Math.hypot(halfTanW, halfTanH));

    return {
        ...rawItem,
        mapped: true,
        visible: rawItem.visible !== false,
        ra: cleanRa,
        dec: cleanDec,
        fov_w: clampedW,
        fov_h: clampedH,
        rotation_deg: ((rotDeg % 360) + 360) % 360,
        flip_x: flipX,
        areaDegSq: clampedW * clampedH,
        patchId: getSkyPatchId(cleanRa, cleanDec),
        tx: basis.tx,
        ty: basis.ty,
        tz: basis.tz,
        lx: (basis.tx + halfTanW * leftX) * invLR,
        ly: (basis.ty + halfTanW * leftY) * invLR,
        lz: (basis.tz + halfTanW * leftZ) * invLR,
        rx: (basis.tx - halfTanW * leftX) * invLR,
        ry: (basis.ty - halfTanW * leftY) * invLR,
        rz: (basis.tz - halfTanW * leftZ) * invLR,
        topX: (basis.tx + halfTanH * upX) * invTB,
        topY: (basis.ty + halfTanH * upY) * invTB,
        topZ: (basis.tz + halfTanH * upZ) * invTB,
        botX: (basis.tx - halfTanH * upX) * invTB,
        botY: (basis.ty - halfTanH * upY) * invTB,
        botZ: (basis.tz - halfTanH * upZ) * invTB,
        radiusRad,
        cosR: Math.cos(radiusRad),
        sinR: Math.sin(radiusRad)
    };
};

const applyPreparedImageList = (rawList) => {
    const prepared = (Array.isArray(rawList) ? rawList : [])
        .map(prepareUserSkyImageGeometry)
        .filter(Boolean);

    // Sort widest-area photos first so close-up high-detail photos naturally inlay on top
    const mapped = prepared
        .filter((it) => it.mapped && it.visible && !it.removed && it.url)
        .sort((a, b) => b.areaDegSq - a.areaDegSq);

    userSkyImages.value = prepared;
    mappedUserSkyImages.value = mapped;
    userImagesVersion.value++;
};

const reportScanErrors = (errors) => {
    if (!Array.isArray(errors) || errors.length === 0) return;
    const preview = errors.slice(0, 3).join(' · ');
    const more = errors.length > 3 ? ` (+${errors.length - 3} more)` : '';
    pushErrorToast(`${preview}${more}`, 'Sky Photo Folder Issue');
};

export const refreshUserImages = async (rescan = false) => {
    if (fetchPromise && !rescan) return fetchPromise;

    isLoadingUserImages.value = true;
    const qs = rescan ? '?rescan=true' : '';
    fetchPromise = (async () => {
        try {
            const resp = await fetch(`/api/user-images${qs}`);
            if (!resp.ok) {
                const body = await resp.json().catch(() => ({}));
                throw new Error(body.detail || `HTTP ${resp.status}`);
            }
            const data = await resp.json();
            if (userImagesSourceMode.value === 'browser' && !data.folder && userSkyImages.value.length > 0 && !rescan) {
                return userSkyImages.value;
            }
            revokeActiveBlobUrls();
            userImagesSourceMode.value = 'local';
            userImagesFolder.value = String(data.folder || '');
            applyPreparedImageList(data.images || []);
            reportScanErrors(data.errors);
            loadedOnce = true;
            return userSkyImages.value;
        } catch (err) {
            pushErrorToast(err.message || 'Could not load user sky images.', 'User Sky Photos');
            return userSkyImages.value;
        } finally {
            isLoadingUserImages.value = false;
            fetchPromise = null;
        }
    })();

    return fetchPromise;
};

export const ensureUserImagesLoaded = () => {
    if (!loadedOnce) {
        return refreshUserImages(false);
    }
    return Promise.resolve(userSkyImages.value);
};

export const setUserImagesFolderPath = async (folderPath) => {
    isLoadingUserImages.value = true;
    try {
        const resp = await fetch('/api/user-images/folder', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ folder: String(folderPath || '').trim() })
        });
        if (!resp.ok) {
            const body = await resp.json().catch(() => ({}));
            throw new Error(body.detail || `Failed to set folder (HTTP ${resp.status})`);
        }
        const data = await resp.json();
        revokeActiveBlobUrls();
        userImagesSourceMode.value = 'local';
        userImagesFolder.value = String(data.folder || '');
        applyPreparedImageList(data.images || []);
        reportScanErrors(data.errors);
        loadedOnce = true;
        if (data.folder) showUserImages.value = true;
        return { ok: true, data };
    } catch (err) {
        pushErrorToast(err.message || 'Could not open selected image folder.', 'Folder Selection Error');
        return { ok: false, error: err.message };
    } finally {
        isLoadingUserImages.value = false;
    }
};

export const pickNativeUserImagesFolder = async () => {
    isLoadingUserImages.value = true;
    try {
        const resp = await fetch('/api/user-images/pick-folder', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ auto_apply: true })
        });
        if (!resp.ok) {
            const body = await resp.json().catch(() => ({}));
            throw new Error(body.detail || `Folder picker failed (HTTP ${resp.status})`);
        }
        const data = await resp.json();
        if (!data.supported) {
            return { supported: false, cancelled: false };
        }
        if (data.cancelled) {
            return { supported: true, cancelled: true };
        }
        if (data.scan) {
            revokeActiveBlobUrls();
            userImagesSourceMode.value = 'local';
            userImagesFolder.value = String(data.scan.folder || data.folder || '');
            applyPreparedImageList(data.scan.images || []);
            reportScanErrors(data.scan.errors);
            loadedOnce = true;
            showUserImages.value = true;
        }
        return { supported: true, cancelled: false, folder: userImagesFolder.value };
    } catch (err) {
        pushErrorToast(err.message || 'Failed to open folder picker.', 'Folder Picker Error');
        return { supported: true, cancelled: true, error: err.message };
    } finally {
        isLoadingUserImages.value = false;
    }
};

export const clearUserImagesFolder = async () => {
    revokeActiveBlobUrls();
    if (userImagesSourceMode.value === 'browser') {
        userImagesFolder.value = '';
        userImagesSourceMode.value = 'local';
        applyPreparedImageList([]);
        return;
    }
    await setUserImagesFolderPath('');
};

export const updateUserImageOverride = async (item, patch) => {
    if (!item || !patch) return false;
    const ovKey = item.override_key;

    if (userImagesSourceMode.value === 'browser' || String(ovKey || '').startsWith('browser::')) {
        const key = ovKey || `browser::${userImagesFolder.value}::${item.filename}`;
        const all = readBrowserOverrides();
        const cur = { ...(all[key] || {}) };
        if (patch.reset_manual) {
            delete cur.ra;
            delete cur.dec;
            delete cur.fov_w;
            delete cur.fov_h;
            delete cur.rotation_deg;
            delete cur.flip_x;
            delete cur.manual;
            delete cur.solved_source;
        } else if (SOLVED_SOURCES.has(patch.solved_source)) {
            for (const fk of ['ra', 'dec', 'fov_w', 'fov_h', 'rotation_deg']) {
                if (patch[fk] !== undefined && patch[fk] !== null && Number.isFinite(Number(patch[fk]))) {
                    cur[fk] = Number(patch[fk]);
                }
            }
            if (patch.flip_x !== undefined) cur.flip_x = Boolean(patch.flip_x);
            cur.solved_source = patch.solved_source;
            delete cur.manual;
        } else {
            for (const fk of ['ra', 'dec', 'fov_w', 'fov_h', 'rotation_deg']) {
                if (patch[fk] !== undefined && patch[fk] !== null && Number.isFinite(Number(patch[fk]))) {
                    cur[fk] = Number(patch[fk]);
                    cur.manual = true;
                    delete cur.solved_source;
                }
            }
            if (patch.flip_x !== undefined) {
                cur.flip_x = Boolean(patch.flip_x);
                cur.manual = true;
                delete cur.solved_source;
            }
        }
        if (patch.visible !== undefined) cur.visible = Boolean(patch.visible);
        if (patch.removed !== undefined) cur.removed = Boolean(patch.removed);
        if (typeof patch.label === 'string' && patch.label.trim()) cur.label = patch.label.trim();
        all[key] = cur;
        writeBrowserOverrides(all);

        const nextList = userSkyImages.value.map((existing) => {
            if (existing.id !== item.id) return existing;
            const merged = { ...existing, ...cur, override_key: key };
            const hasCoords =
                Number.isFinite(Number(merged.ra)) &&
                Number.isFinite(Number(merged.dec)) &&
                Number.isFinite(Number(merged.fov_w)) &&
                Number.isFinite(Number(merged.fov_h));
            if (cur.solved_source && hasCoords) {
                merged.mapped = true;
                merged.meta_source = cur.solved_source;
                merged.is_plate_solved = true;
                merged.needs_review = false;
            } else if (cur.manual && hasCoords) {
                merged.mapped = true;
                merged.meta_source = 'manual';
                merged.needs_review = false;
            }
            return merged;
        });
        applyPreparedImageList(nextList);
        return true;
    }

    try {
        const resp = await fetch('/api/user-images/override', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ override_key: ovKey, patch })
        });
        if (!resp.ok) {
            const body = await resp.json().catch(() => ({}));
            throw new Error(body.detail || `Failed to save override (HTTP ${resp.status})`);
        }
        const data = await resp.json();
        if (Array.isArray(data.images)) {
            applyPreparedImageList(data.images);
        }
        return true;
    } catch (err) {
        pushErrorToast(err.message || 'Could not save photo alignment override.', 'Save Failed');
        return false;
    }
};

// --- BROWSER FOLDER FALLBACK WCS / AVM / SIDECAR PARSER ---

const computeLinearWcsFootprintJs = (
    crvalRa,
    crvalDec,
    crpix1,
    crpix2,
    cdMat,
    widthPx,
    heightPx,
    yOriginBottom = true
) => {
    if (widthPx <= 0 || heightPx <= 0 || !Number.isFinite(crvalRa) || !Number.isFinite(crvalDec)) {
        return null;
    }
    const [[cd11, cd12], [cd21, cd22]] = cdMat;
    if (![cd11, cd12, cd21, cd22].every(Number.isFinite)) return null;
    if (Math.abs(cd11 * cd22 - cd12 * cd21) < 1e-18) return null;

    const b0 = makeTangentBasis(wrapRaDeg(crvalRa), Math.max(-89.9999, Math.min(89.9999, crvalDec)));
    const w = Number(widthPx);
    const h = Number(heightPx);

    const dispToRay = (xd, yd) => {
        const p1 = xd + 1.0;
        const p2 = yOriginBottom ? h - yd : yd + 1.0;
        const dp1 = p1 - crpix1;
        const dp2 = p2 - crpix2;
        const xi = (cd11 * dp1 + cd12 * dp2) * DEG2RAD;
        const eta = (cd21 * dp1 + cd22 * dp2) * DEG2RAD;
        const rx = b0.tx + xi * b0.ex + eta * b0.nx;
        const ry = b0.ty + xi * b0.ey + eta * b0.ny;
        const rz = b0.tz + xi * b0.ez + eta * b0.nz;
        const len = Math.hypot(rx, ry, rz) || 1.0;
        return [rx / len, ry / len, rz / len];
    };

    const xc = 0.5 * (w - 1.0);
    const yc = 0.5 * (h - 1.0);
    const vc = dispToRay(xc, yc);
    const vl = dispToRay(-0.5, yc);
    const vr = dispToRay(w - 0.5, yc);
    const vt = dispToRay(xc, -0.5);
    const vb = dispToRay(xc, h - 0.5);

    const raC = wrapRaDeg(Math.atan2(vc[1], vc[0]) * RAD2DEG);
    const decC = Math.max(-89.9999, Math.min(89.9999, Math.asin(Math.max(-1, Math.min(1, vc[2]))) * RAD2DEG));

    const sphAngle = (a, b) => {
        const cx = a[1] * b[2] - a[2] * b[1];
        const cy = a[2] * b[0] - a[0] * b[2];
        const cz = a[0] * b[1] - a[1] * b[0];
        const dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
        return Math.atan2(Math.hypot(cx, cy, cz), dot) * RAD2DEG;
    };

    const fovW = sphAngle(vl, vr);
    const fovH = sphAngle(vt, vb);
    if (!(fovW > 1e-5 && fovW < 175 && fovH > 1e-5 && fovH < 175)) return null;

    const bc = makeTangentBasis(raC, decC);
    const up = [vt[0] - vb[0], vt[1] - vb[1], vt[2] - vb[2]];
    const lf = [vl[0] - vr[0], vl[1] - vr[1], vl[2] - vr[2]];
    const uE = up[0] * bc.ex + up[1] * bc.ey + up[2] * bc.ez;
    const uN = up[0] * bc.nx + up[1] * bc.ny + up[2] * bc.nz;
    const lE = lf[0] * bc.ex + lf[1] * bc.ey + lf[2] * bc.ez;
    const lN = lf[0] * bc.nx + lf[1] * bc.ny + lf[2] * bc.nz;

    return {
        ra: Number(raC.toFixed(6)),
        dec: Number(decC.toFixed(6)),
        fov_w: Number(fovW.toFixed(5)),
        fov_h: Number(fovH.toFixed(5)),
        rotation_deg: Number((((Math.atan2(uE, uN) * RAD2DEG) % 360) + 360) % 360),
        flip_x: lE * uN - lN * uE < 0
    };
};

const extractCdFromKvJs = (kv) => {
    const num = (k) => {
        const v = parseFloat(String(kv[k] ?? '').replace(/['"]/g, '').trim());
        return Number.isFinite(v) ? v : null;
    };
    const crval1 = num('CRVAL1');
    const crval2 = num('CRVAL2');
    const crpix1 = num('CRPIX1');
    const crpix2 = num('CRPIX2');
    if (crval1 === null || crval2 === null || crpix1 === null || crpix2 === null) return null;

    const ctype1 = String(kv.CTYPE1 || 'RA---TAN').toUpperCase();
    const ctype2 = String(kv.CTYPE2 || 'DEC--TAN').toUpperCase();
    const swapped = ctype1.startsWith('DEC') && ctype2.startsWith('RA');

    const cd11 = num('CD1_1');
    const cd12 = num('CD1_2');
    const cd21 = num('CD2_1');
    const cd22 = num('CD2_2');
    let m11;
    let m12;
    let m21;
    let m22;

    if ([cd11, cd12, cd21, cd22].some((v) => v !== null)) {
        m11 = cd11 ?? 0;
        m12 = cd12 ?? 0;
        m21 = cd21 ?? 0;
        m22 = cd22 ?? 0;
    } else {
        const cdelt1 = num('CDELT1');
        const cdelt2 = num('CDELT2');
        if (cdelt1 === null || cdelt2 === null) return null;
        const crota = (num('CROTA2') ?? num('CROTA1') ?? 0) * DEG2RAD;
        m11 = cdelt1 * Math.cos(crota);
        m12 = -cdelt2 * Math.sin(crota);
        m21 = cdelt1 * Math.sin(crota);
        m22 = cdelt2 * Math.cos(crota);
    }

    const ra0 = swapped ? crval2 : crval1;
    const dec0 = swapped ? crval1 : crval2;
    const cdMat = swapped
        ? [[m21, m22], [m11, m12]]
        : [[m11, m12], [m21, m22]];
    return { ra0, dec0, crpix1, crpix2, cdMat };
};

export const parseIniOrWcsSidecarJs = (text, isWcs, widthPx, heightPx) => {
    const kv = {};
    let refW = widthPx;
    let refH = heightPx;

    if (isWcs) {
        const cards = text.includes('\n')
            ? text.split(/\r?\n/)
            : (text.match(/.{1,80}/g) || []);
        for (const card of cards) {
            const eqIdx = card.indexOf('=');
            if (eqIdx <= 0 || eqIdx > 10) continue;
            const k = card.slice(0, eqIdx).trim().toUpperCase();
            const valPart = card.slice(eqIdx + 1).split('/')[0].trim();
            kv[k] = valPart;
        }
        const iw = parseFloat(kv.IMAGEW || kv.NAXIS1);
        const ih = parseFloat(kv.IMAGEH || kv.NAXIS2);
        if (iw > 0 && ih > 0) {
            refW = iw;
            refH = ih;
        }
    } else {
        for (const rawLine of text.split(/\r?\n/)) {
            const line = rawLine.trim();
            if (!line || line.startsWith('#') || line.startsWith(';') || !line.includes('=')) continue;
            // Split on the FIRST "=" only; values may themselves contain "=".
            const eqIdx = line.indexOf('=');
            const k = line.slice(0, eqIdx).trim().toUpperCase();
            const v = line.slice(eqIdx + 1).split(' / ')[0].trim();
            kv[k] = v;
            if (k === 'DIMENSIONS') {
                const m = v.match(/^(\d+)\s*[xX,]\s*(\d+)/);
                if (m) {
                    refW = parseInt(m[1], 10);
                    refH = parseInt(m[2], 10);
                }
            }
        }
        if (String(kv.PLTSOLVD || 'T').toUpperCase().startsWith('F')) return null;
    }

    const parsed = extractCdFromKvJs(kv);
    if (!parsed) return null;
    let { crpix1, crpix2, cdMat } = parsed;
    if (refW > 0 && refH > 0 && (refW !== widthPx || refH !== heightPx)) {
        const sx = refW / widthPx;
        const sy = refH / heightPx;
        crpix1 = (crpix1 - 0.5) / sx + 0.5;
        crpix2 = (crpix2 - 0.5) / sy + 0.5;
        cdMat = [
            [cdMat[0][0] * sx, cdMat[0][1] * sy],
            [cdMat[1][0] * sx, cdMat[1][1] * sy]
        ];
    }
    const isAstrometryNet = isWcs && /ASTROMETRY\.NET/i.test(text) && !/ASTAP/i.test(text);
    const fp = computeLinearWcsFootprintJs(
        parsed.ra0,
        parsed.dec0,
        crpix1,
        crpix2,
        cdMat,
        widthPx,
        heightPx,
        !isAstrometryNet
    );
    if (fp) {
        fp.meta_source = isWcs ? 'sidecar_wcs' : 'astap_ini';
        fp.is_plate_solved = true;
    }
    return fp;
};

const parseXmpAvmJs = (xmlText, widthPx, heightPx) => {
    if (!xmlText || (!xmlText.includes('Spatial.') && !xmlText.includes('CRVAL1'))) return null;
    if (typeof DOMParser === 'undefined') return null;

    const doc = new DOMParser().parseFromString(xmlText, 'application/xml');
    const props = {};
    const localName = (n) => (n.includes(':') ? n.split(':')[1] : n);

    const allEls = doc.getElementsByTagName('*');
    for (let i = 0; i < allEls.length; i++) {
        const el = allEls[i];
        if (el.attributes) {
            for (let a = 0; a < el.attributes.length; a++) {
                const attr = el.attributes[a];
                const lk = localName(attr.name);
                if (lk.startsWith('Spatial.')) {
                    props[lk] = attr.value.split(';').map((s) => s.trim()).filter(Boolean);
                }
            }
        }
        const lt = localName(el.tagName);
        if (lt.startsWith('Spatial.')) {
            const lis = [];
            const children = el.getElementsByTagName('*');
            for (let c = 0; c < children.length; c++) {
                if (localName(children[c].tagName) === 'li' && children[c].textContent?.trim()) {
                    lis.push(children[c].textContent.trim());
                }
            }
            if (lis.length > 0) {
                props[lt] = lis;
            } else if (el.textContent?.trim()) {
                props[lt] = el.textContent.trim().split(';').map((s) => s.trim()).filter(Boolean);
            }
        }
    }

    const refVal = props['Spatial.ReferenceValue'] || [];
    if (refVal.length < 2) return null;
    const ra0 = parseFloat(refVal[0]);
    const dec0 = parseFloat(refVal[1]);
    if (!Number.isFinite(ra0) || !Number.isFinite(dec0)) return null;

    const refDim = props['Spatial.ReferenceDimension'] || [];
    const baseW = refDim.length >= 2 ? parseFloat(refDim[0]) || widthPx : widthPx;
    const baseH = refDim.length >= 2 ? parseFloat(refDim[1]) || heightPx : heightPx;

    const refPix = props['Spatial.ReferencePixel'] || [];
    let crpix1 = refPix.length >= 2 ? parseFloat(refPix[0]) : 0.5 * (baseW + 1);
    let crpix2 = refPix.length >= 2 ? parseFloat(refPix[1]) : 0.5 * (baseH + 1);
    if (!Number.isFinite(crpix1) || !Number.isFinite(crpix2)) {
        crpix1 = 0.5 * (baseW + 1);
        crpix2 = 0.5 * (baseH + 1);
    }

    let cdMat;
    const cdVals = (props['Spatial.CDMatrix'] || []).map(parseFloat);
    if (cdVals.length >= 4 && cdVals.slice(0, 4).every(Number.isFinite)) {
        cdMat = [
            [cdVals[0], cdVals[1]],
            [cdVals[2], cdVals[3]]
        ];
    } else {
        const scaleVals = (props['Spatial.Scale'] || []).map(parseFloat);
        if (scaleVals.length < 2 || !Number.isFinite(scaleVals[0]) || !Number.isFinite(scaleVals[1])) {
            return null;
        }
        const rot = parseFloat((props['Spatial.Rotation'] || [])[0]) || 0;
        const rho = -rot * DEG2RAD;
        cdMat = [
            [scaleVals[0] * Math.cos(rho), -scaleVals[1] * Math.sin(rho)],
            [scaleVals[0] * Math.sin(rho), scaleVals[1] * Math.cos(rho)]
        ];
    }

    if (baseW > 0 && baseH > 0 && (baseW !== widthPx || baseH !== heightPx)) {
        const sx = baseW / widthPx;
        const sy = baseH / heightPx;
        crpix1 = (crpix1 - 0.5) / sx + 0.5;
        crpix2 = (crpix2 - 0.5) / sy + 0.5;
        cdMat = [
            [cdMat[0][0] * sx, cdMat[0][1] * sy],
            [cdMat[1][0] * sx, cdMat[1][1] * sy]
        ];
    }

    const fp = computeLinearWcsFootprintJs(ra0, dec0, crpix1, crpix2, cdMat, widthPx, heightPx, true);
    if (fp) {
        fp.meta_source = 'avm_xmp';
        fp.is_plate_solved = true;
    }
    return fp;
};

const extractXmpFromFileBlob = async (file) => {
    const readChunkText = async (blobSlice) => {
        const buf = await blobSlice.arrayBuffer();
        return new TextDecoder('utf-8', { fatal: false }).decode(buf);
    };
    const findPacket = (str) => {
        const m = str.match(/<(?:x:xmpmeta|rdf:RDF)[\s\S]*?<\/(?:x:xmpmeta|rdf:RDF)>/i);
        return m ? m[0] : null;
    };
    const headLen = Math.min(file.size, 512 * 1024);
    const headStr = await readChunkText(file.slice(0, headLen));
    const hitHead = findPacket(headStr);
    if (hitHead) return hitHead;
    if (file.size > headLen) {
        const tailStr = await readChunkText(file.slice(Math.max(0, file.size - 512 * 1024)));
        return findPacket(tailStr);
    }
    return null;
};

const measureBlobImageDims = (blobUrl) =>
    new Promise((resolve, reject) => {
        const img = new Image();
        img.onload = () => resolve({ width: img.naturalWidth, height: img.naturalHeight });
        img.onerror = () => reject(new Error('Failed to decode image dimensions'));
        img.src = blobUrl;
    });

const matchCatalogByFilenameJs = (filename, catalogObjects, settings, widthPx, heightPx) => {
    if (!Array.isArray(catalogObjects) || catalogObjects.length === 0) return null;
    const stem = filename.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ');
    const m = stem.match(
        /(?:^|[^A-Za-z0-9])(M\s*\d{1,3}|NGC\s*\d{1,4}[A-Za-z]?|IC\s*\d{1,4}[A-Za-z]?|SH\s*2[\s_-]*\d{1,3}|LDN\s*\d{1,4}|LBN\s*\d{1,4}|B\s*\d{1,3}|VDB\s*\d{1,3}|C\s*\d{1,3})(?:$|[^A-Za-z0-9])/i
    );
    if (!m) return null;
    const norm = m[1].replace(/[\s_-]+/g, '').toUpperCase();
    const hit = catalogObjects.find((o) => {
        if (!o?.name) return false;
        if (o.name.replace(/[\s_-]+/g, '').toUpperCase() === norm) return true;
        if (o.aliases) {
            return String(o.aliases)
                .split(',')
                .some((al) => al.replace(/[\s_-]+/g, '').toUpperCase() === norm);
        }
        return false;
    });
    if (!hit) return null;

    const sFov = computeSensorFov(settings?.telescope, settings?.camera);
    const major = sFov.w > 0 && sFov.h > 0 ? Math.max(sFov.w, sFov.h) : 1.5;
    const aspect = widthPx > 0 && heightPx > 0 ? widthPx / heightPx : 1.5;
    const fovW = aspect >= 1 ? major : major * aspect;
    const fovH = aspect >= 1 ? major / aspect : major;

    return {
        ra: Number(parseFloat(hit.ra).toFixed(6)),
        dec: Number(parseFloat(hit.dec).toFixed(6)),
        fov_w: Number(fovW.toFixed(4)),
        fov_h: Number(fovH.toFixed(4)),
        rotation_deg: 0,
        flip_x: false,
        meta_source: 'filename',
        is_plate_solved: false,
        needs_review: true,
        target_name: hit.name
    };
};

export const loadUserImagesFromBrowserFiles = async (fileList, settings = {}, catalogObjects = []) => {
    const files = Array.from(fileList || []);
    if (files.length === 0) return;

    isLoadingUserImages.value = true;
    const errors = [];
    try {
        revokeActiveBlobUrls();

        const firstRel = files[0].webkitRelativePath || '';
        const folderLabel = firstRel.includes('/') ? firstRel.split('/')[0] : 'Browser Folder';

        const sidecars = new Map();
        const imageFiles = [];
        for (const f of files) {
            const name = f.name || '';
            const dot = name.lastIndexOf('.');
            if (dot <= 0) continue;
            const ext = name.slice(dot).toLowerCase();
            const stem = name.slice(0, dot).toLowerCase();
            if (ext === '.wcs' || ext === '.ini' || ext === '.xmp') {
                let rec = sidecars.get(stem) || sidecars.get(name.toLowerCase());
                if (!rec) {
                    rec = {};
                }
                rec[ext.slice(1)] = f;
                sidecars.set(stem, rec);
                sidecars.set(name.toLowerCase(), rec);
            } else if (
                ['.jpg', '.jpeg', '.png', '.webp', '.tif', '.tiff', '.fits', '.fit', '.fts'].includes(ext)
            ) {
                imageFiles.push({ file: f, name, ext, stem });
            }
        }

        imageFiles.sort((a, b) => a.name.localeCompare(b.name));
        const overrides = readBrowserOverrides();
        const items = [];

        for (let idx = 0; idx < imageFiles.length; idx++) {
            userImagesScanProgress.value = { current: idx + 1, total: imageFiles.length };
            const { file, name, ext, stem } = imageFiles[idx];
            const sc = sidecars.get(stem) || sidecars.get(name.toLowerCase()) || {};
            const ovKey = `browser::${folderLabel}::${name}`;
            let baseItem = null;

            try {
                if (['.fits', '.fit', '.fts', '.tif', '.tiff'].includes(ext)) {
                    const formData = new FormData();
                    formData.append('file', file, name);
                    const resp = await fetch('/api/user-images/convert-upload', {
                        method: 'POST',
                        body: formData
                    });
                    if (!resp.ok) {
                        const errBody = await resp.json().catch(() => ({}));
                        throw new Error(errBody.detail || `HTTP ${resp.status}`);
                    }
                    baseItem = await resp.json();
                    if (!baseItem.is_plate_solved && (sc.wcs || sc.ini || sc.xmp)) {
                        let scMeta = null;
                        if (sc.wcs) {
                            scMeta = parseIniOrWcsSidecarJs(
                                await sc.wcs.text(),
                                true,
                                baseItem.width_px,
                                baseItem.height_px
                            );
                        }
                        if (!scMeta && sc.ini) {
                            scMeta = parseIniOrWcsSidecarJs(
                                await sc.ini.text(),
                                false,
                                baseItem.width_px,
                                baseItem.height_px
                            );
                        }
                        if (!scMeta && sc.xmp) {
                            scMeta = parseXmpAvmJs(
                                await sc.xmp.text(),
                                baseItem.width_px,
                                baseItem.height_px
                            );
                        }
                        if (scMeta) {
                            Object.assign(baseItem, scMeta, { mapped: true, needs_review: false });
                        }
                    }
                } else {
                    const blobUrl = URL.createObjectURL(file);
                    activeBlobUrls.add(blobUrl);
                    const { width, height } = await measureBlobImageDims(blobUrl);

                    let meta = null;
                    if (sc.wcs) {
                        meta = parseIniOrWcsSidecarJs(await sc.wcs.text(), true, width, height);
                    }
                    if (!meta && sc.ini) {
                        meta = parseIniOrWcsSidecarJs(await sc.ini.text(), false, width, height);
                    }
                    if (!meta && sc.xmp) {
                        meta = parseXmpAvmJs(await sc.xmp.text(), width, height);
                    }
                    if (!meta) {
                        const xmpStr = await extractXmpFromFileBlob(file);
                        if (xmpStr) {
                            meta = parseXmpAvmJs(xmpStr, width, height);
                        }
                    }
                    if (!meta) {
                        meta = matchCatalogByFilenameJs(name, catalogObjects, settings, width, height);
                    }

                    baseItem = {
                        id: `br_${idx}_${Date.now()}`,
                        filename: name,
                        label: meta?.target_name || name.replace(/\.[^.]+$/, ''),
                        width_px: width,
                        height_px: height,
                        url: blobUrl,
                        mapped: Boolean(meta),
                        visible: true,
                        ra: meta?.ra ?? null,
                        dec: meta?.dec ?? null,
                        fov_w: meta?.fov_w ?? null,
                        fov_h: meta?.fov_h ?? null,
                        rotation_deg: meta?.rotation_deg ?? 0,
                        flip_x: Boolean(meta?.flip_x),
                        meta_source: meta?.meta_source || 'unmapped',
                        is_plate_solved: Boolean(meta?.is_plate_solved),
                        needs_review: Boolean(meta ? meta.needs_review : true)
                    };
                }

                baseItem.override_key = ovKey;
                browserFilesById.set(baseItem.id, file);
                const ov = overrides[ovKey];
                if (ov && typeof ov === 'object') {
                    Object.assign(baseItem, ov);
                    const hasCoords =
                        Number.isFinite(Number(baseItem.ra)) &&
                        Number.isFinite(Number(baseItem.dec)) &&
                        Number.isFinite(Number(baseItem.fov_w)) &&
                        Number.isFinite(Number(baseItem.fov_h));
                    if (ov.solved_source && hasCoords) {
                        baseItem.mapped = true;
                        baseItem.meta_source = ov.solved_source;
                        baseItem.is_plate_solved = true;
                        baseItem.needs_review = false;
                    } else if (ov.manual && hasCoords) {
                        baseItem.mapped = true;
                        baseItem.meta_source = 'manual';
                        baseItem.needs_review = false;
                    }
                }
                items.push(baseItem);
            } catch (fileErr) {
                errors.push(`${name}: ${fileErr.message || 'Failed to read image'}`);
            }
        }

        if (imageFiles.length === 0) {
            pushErrorToast(
                'No supported image files (.jpg, .png, .webp, .tif, .fits) were found in the selected folder.',
                'Empty Image Folder'
            );
        }

        userImagesSourceMode.value = 'browser';
        userImagesFolder.value = folderLabel;
        applyPreparedImageList(items);
        reportScanErrors(errors);
        loadedOnce = true;
        if (items.length > 0) showUserImages.value = true;
    } catch (err) {
        pushErrorToast(err.message || 'Could not process browser image folder.', 'Folder Load Error');
    } finally {
        isLoadingUserImages.value = false;
    }
};

// --- PLATE SOLVING CLIENT ACTIONS (ASTAP CLI & ASTROMETRY.NET API) ---

export const fetchPlateSolverStatus = async () => {
    try {
        const resp = await fetch('/api/user-images/solver-status');
        if (resp.ok) {
            plateSolverStatus.value = await resp.json();
        }
    } catch {
        // Ignore background status probe errors
    }
    return plateSolverStatus.value;
};

// --- IN-APP SOLVER DOWNLOADS (fixed, checksum-verified downloads run on the server) ---

// Polls a background download's status while it runs and reports how it ended.
const createSolverDownload = ({ endpoint, title, doneMessage, failedTitle }) => {
    const status = ref(null);
    let pollTimer = null;

    const schedulePoll = () => {
        if (pollTimer) clearTimeout(pollTimer);
        pollTimer = null;
        if (status.value?.state === 'running') {
            pollTimer = setTimeout(fetchStatus, 1500);
        }
    };

    const fetchStatus = async () => {
        const wasRunning = status.value?.state === 'running';
        try {
            const resp = await fetch(endpoint);
            if (resp.ok) {
                status.value = await resp.json();
            }
        } catch {
            // Ignore background status probe errors
        }
        const st = status.value;
        if (wasRunning && st && st.state !== 'running') {
            if (st.state === 'done') {
                pushToast(doneMessage, { title, type: 'info', autoCloseMs: 5000 });
            } else if (st.state === 'error') {
                pushErrorToast(st.message || `The ${title} download failed.`, failedTitle);
            }
            fetchPlateSolverStatus();
        }
        schedulePoll();
        return st;
    };

    const postAction = async (action) => {
        try {
            const resp = await fetch(`${endpoint}/${action}`, { method: 'POST' });
            const body = await resp.json().catch(() => ({}));
            if (!resp.ok) {
                throw new Error(body.detail || `HTTP ${resp.status}`);
            }
            status.value = body;
            schedulePoll();
            return true;
        } catch (err) {
            pushErrorToast(err.message || `${title} request failed.`, title);
            return false;
        }
    };

    return {
        status,
        fetchStatus,
        start: () => postAction('download'),
        cancel: () => postAction('cancel')
    };
};

// Skyshot index: runs Skyshot's own pinned fetch_data.py on the server.
const skyshotIndexDownload = createSolverDownload({
    endpoint: '/api/user-images/skyshot-index',
    title: 'Skyshot Index',
    doneMessage: 'Skyshot index installed. Skyshot is ready to plate-solve.',
    failedTitle: 'Skyshot Index Download Failed'
});
export const skyshotIndexStatus = skyshotIndexDownload.status;
export const fetchSkyshotIndexStatus = skyshotIndexDownload.fetchStatus;
export const startSkyshotIndexDownload = skyshotIndexDownload.start;
export const cancelSkyshotIndexDownload = skyshotIndexDownload.cancel;

// ASTAP: command-line solver + D50 star database, pinned SourceForge downloads.
const astapDownload = createSolverDownload({
    endpoint: '/api/user-images/astap',
    title: 'ASTAP',
    doneMessage: 'ASTAP and its star database are installed. ASTAP is ready to plate-solve.',
    failedTitle: 'ASTAP Download Failed'
});
export const astapDownloadStatus = astapDownload.status;
export const fetchAstapDownloadStatus = astapDownload.fetchStatus;
export const startAstapDownload = astapDownload.start;
export const cancelAstapDownload = astapDownload.cancel;

export const savePlateSolverSettings = async (patch) => {
    try {
        const resp = await fetch('/api/user-images/solver-settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(patch || {})
        });
        if (!resp.ok) {
            const body = await resp.json().catch(() => ({}));
            throw new Error(body.detail || `Failed to save solver settings (HTTP ${resp.status})`);
        }
        const data = await resp.json();
        plateSolverStatus.value = data;
        pushToast('Plate-solving settings saved.', {
            title: 'Solver Settings',
            type: 'info',
            autoCloseMs: 3200
        });
        return { ok: true, data };
    } catch (err) {
        pushErrorToast(err.message || 'Could not save plate-solving settings.', 'Solver Settings Error');
        return { ok: false, error: err.message };
    }
};

export const solveUserSkyImage = async (item, solverName = 'astap', explicitHints = {}) => {
    if (!item?.id) return { ok: false };
    if (solvingImageIds.value[item.id]) return { ok: false };

    solvingImageIds.value = { ...solvingImageIds.value, [item.id]: solverName };
    const hints = { ...explicitHints };
    if (hints.ra === undefined && Number.isFinite(Number(item.ra))) hints.ra = Number(item.ra);
    if (hints.dec === undefined && Number.isFinite(Number(item.dec))) hints.dec = Number(item.dec);
    if (hints.fov_w === undefined && Number.isFinite(Number(item.fov_w))) hints.fov_w = Number(item.fov_w);
    if (hints.fov_h === undefined && Number.isFinite(Number(item.fov_h))) hints.fov_h = Number(item.fov_h);

    const solverLabel = SOLVER_LABELS[solverName] || solverName;

    try {
        if (userImagesSourceMode.value === 'browser') {
            const fileObj = browserFilesById.get(item.id);
            if (!fileObj) {
                throw new Error('Browser file reference expired; please re-select the folder.');
            }
            const formData = new FormData();
            formData.append('file', fileObj, item.filename || fileObj.name);
            formData.append('solver', solverName);
            formData.append('hints_json', JSON.stringify(hints));

            const resp = await fetch('/api/user-images/solve-upload', {
                method: 'POST',
                body: formData
            });
            if (!resp.ok) {
                const body = await resp.json().catch(() => ({}));
                throw new Error(body.detail || `${solverLabel} solve failed (HTTP ${resp.status})`);
            }
            const data = await resp.json();
            const solved = data.solved;
            await updateUserImageOverride(item, {
                ra: solved.ra,
                dec: solved.dec,
                fov_w: solved.fov_w,
                fov_h: solved.fov_h,
                rotation_deg: solved.rotation_deg,
                flip_x: solved.flip_x,
                solved_source: SOLVED_SOURCE_TAGS[solverName] || 'astrometry_solved',
                visible: true
            });
            showUserImages.value = true;
            pushToast(
                `Solved "${item.label || item.filename}" (${solved.fov_w.toFixed(2)}° × ${solved.fov_h.toFixed(2)}°, PA ${solved.rotation_deg.toFixed(1)}°).`,
                { title: `${solverLabel} Plate Solve`, type: 'info', autoCloseMs: 4500 }
            );
            return { ok: true, solved };
        }

        const resp = await fetch('/api/user-images/solve', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                image_id: item.id,
                solver: solverName,
                hints
            })
        });
        if (!resp.ok) {
            const body = await resp.json().catch(() => ({}));
            throw new Error(body.detail || `${solverLabel} solve failed (HTTP ${resp.status})`);
        }
        const data = await resp.json();
        if (Array.isArray(data.images)) {
            applyPreparedImageList(data.images);
        }
        showUserImages.value = true;
        const s = data.solved;
        if (s) {
            pushToast(
                `Solved "${item.label || item.filename}" (${s.fov_w.toFixed(2)}° × ${s.fov_h.toFixed(2)}°, PA ${s.rotation_deg.toFixed(1)}°).`,
                { title: `${solverLabel} Plate Solve`, type: 'info', autoCloseMs: 4500 }
            );
        }
        return { ok: true, solved: data.solved };
    } catch (err) {
        pushErrorToast(
            `${item.label || item.filename}: ${err.message || 'Plate-solving failed.'}`,
            `${solverLabel} Plate-Solve Failed`
        );
        return { ok: false, error: err.message };
    } finally {
        const nextMap = { ...solvingImageIds.value };
        delete nextMap[item.id];
        solvingImageIds.value = nextMap;
    }
};

// Batch solving lives here (not in the Photos page) so it keeps running and stays
// cancellable when the page is closed and reopened.
export const isBatchSolvingUserImages = ref(false);
let cancelBatchSolveRequested = false;

export const cancelBatchSolveUserImages = () => {
    if (isBatchSolvingUserImages.value) cancelBatchSolveRequested = true;
};

export const batchSolveUserSkyImages = async (items, solverName) => {
    if (isBatchSolvingUserImages.value || !Array.isArray(items) || items.length === 0) return;
    isBatchSolvingUserImages.value = true;
    cancelBatchSolveRequested = false;
    try {
        for (const item of items) {
            if (cancelBatchSolveRequested) break;
            await solveUserSkyImage(item, solverName);
        }
    } finally {
        isBatchSolvingUserImages.value = false;
        cancelBatchSolveRequested = false;
    }
};

// --- INTERACTIVE SKY VIEW VISUAL ALIGNMENT ACTIONS ---

export const refreshAligningDraftGeometry = () => {
    const d = aligningDraft.value;
    if (!d) {
        aligningPreparedGeometry.value = null;
        userImagesVersion.value++;
        return;
    }
    aligningPreparedGeometry.value = prepareUserSkyImageGeometry({
        ...d,
        mapped: true,
        visible: true
    });
    userImagesVersion.value++;
};

export const startInteractivePhotoAlignment = (
    item,
    { fallbackRa = 83.822, fallbackDec = -5.391, settings = {} } = {}
) => {
    if (!item || !item.url) return;

    const aspect =
        item.width_px > 0 && item.height_px > 0 ? item.width_px / item.height_px : 1.5;
    let initFovW = Number(item.fov_w);
    let initFovH = Number(item.fov_h);
    if (!Number.isFinite(initFovW) || !Number.isFinite(initFovH) || initFovW <= 0 || initFovH <= 0) {
        const sFov = computeSensorFov(settings?.telescope, settings?.camera);
        const major = sFov.w > 0 && sFov.h > 0 ? Math.max(sFov.w, sFov.h) : 2.0;
        initFovW = aspect >= 1.0 ? major : major * aspect;
        initFovH = aspect >= 1.0 ? major / aspect : major;
    }

    const initRa =
        item.mapped && Number.isFinite(Number(item.ra)) ? wrapRaDeg(Number(item.ra)) : wrapRaDeg(fallbackRa);
    const initDec =
        item.mapped && Number.isFinite(Number(item.dec))
            ? Math.max(-89.99, Math.min(89.99, Number(item.dec)))
            : Math.max(-89.99, Math.min(89.99, Number(fallbackDec)));

    aligningPhotoId.value = item.id;
    aligningDraft.value = {
        id: item.id,
        label: item.label || item.filename || 'Sky Photo',
        filename: item.filename || '',
        url: item.url,
        width_px: item.width_px || 1000,
        height_px: item.height_px || 667,
        aspectRatio: aspect,
        lockAspect: true,
        previewOpacity: 0.68,
        ra: Number(initRa.toFixed(5)),
        dec: Number(initDec.toFixed(5)),
        fov_w: Number(initFovW.toFixed(4)),
        fov_h: Number(initFovH.toFixed(4)),
        rotation_deg: Number(Number(item.rotation_deg || 0).toFixed(2)),
        flip_x: Boolean(item.flip_x),
        originalItem: item
    };

    showUserImages.value = true;
    revealSkyViewFromUserPhotosPage();
    refreshAligningDraftGeometry();

    const targetMapFov = Math.max(1.5, Math.min(90.0, Math.max(initFovW, initFovH) * 2.8));
    locateInSkyView(initRa, initDec, item.label || item.filename, targetMapFov);
};

export const patchAligningDraft = (patch) => {
    const d = aligningDraft.value;
    if (!d || !patch) return;
    Object.assign(d, patch);
    d.ra = wrapRaDeg(d.ra);
    d.dec = Math.max(-89.99, Math.min(89.99, d.dec));
    d.fov_w = Math.max(0.02, Math.min(165.0, d.fov_w));
    d.fov_h = Math.max(0.02, Math.min(165.0, d.fov_h));
    d.rotation_deg = ((Number(d.rotation_deg) % 360) + 360) % 360;
    refreshAligningDraftGeometry();
};

export const cancelInteractivePhotoAlignment = () => {
    aligningPhotoId.value = null;
    aligningDraft.value = null;
    aligningPreparedGeometry.value = null;
    userImagesVersion.value++;
};

export const commitInteractivePhotoAlignment = async () => {
    const d = aligningDraft.value;
    if (!d || !d.originalItem) return false;
    const ok = await updateUserImageOverride(d.originalItem, {
        ra: Number(d.ra.toFixed(6)),
        dec: Number(d.dec.toFixed(6)),
        fov_w: Number(d.fov_w.toFixed(5)),
        fov_h: Number(d.fov_h.toFixed(5)),
        rotation_deg: Number(d.rotation_deg.toFixed(3)),
        flip_x: Boolean(d.flip_x),
        visible: true
    });
    if (ok) {
        cancelInteractivePhotoAlignment();
        pushToast(`Saved sky placement for "${d.label}".`, {
            title: 'Photo Aligned',
            type: 'info',
            autoCloseMs: 3200
        });
    }
    return ok;
};
