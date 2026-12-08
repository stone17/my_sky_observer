<script setup>
import { ref, computed, watch, onMounted, nextTick } from 'vue';
import {
    revealSkyViewFromUserPhotosPage,
    showUserImages,
    userImagesOpacity,
    userImagesBlendMode,
    showUserImageBorders,
    userImagesFolder,
    userImagesSourceMode,
    userSkyImages,
    mappedUserSkyImages,
    isLoadingUserImages,
    userImagesScanLabel,
    ensureUserImagesLoaded,
    refreshUserImages,
    setUserImagesFolderPath,
    pickNativeUserImagesFolder,
    clearUserImagesFolder,
    updateUserImageOverride,
    loadUserImagesFromBrowserFiles,
    plateSolverStatus,
    solvingImageIds,
    fetchPlateSolverStatus,
    savePlateSolverSettings,
    solveUserSkyImage,
    isBatchSolvingUserImages,
    batchSolveUserSkyImages,
    cancelBatchSolveUserImages,
    startInteractivePhotoAlignment,
    skyshotIndexStatus,
    fetchSkyshotIndexStatus,
    startSkyshotIndexDownload,
    cancelSkyshotIndexDownload,
    astapDownloadStatus,
    fetchAstapDownloadStatus,
    startAstapDownload,
    cancelAstapDownload
} from '../utils/userSkyImages.js';
import { locateInSkyView } from '../utils/skyViewOptions.js';
import { computeSensorFov } from '../utils/fov.js';
import { pushErrorToast } from '../utils/toast.js';
import CollapsibleSection from './CollapsibleSection.vue';

const props = defineProps({
    settings: { type: Object, default: () => ({}) },
    objects: { type: Array, default: () => [] },
    selectedObject: { type: Object, default: null }
});

const pageRootRef = ref(null);
const folderInput = ref('');
const browserDirInputRef = ref(null);
const editingId = ref(null);
const targetSearchQuery = ref('');
const showRemovedImages = ref(false);
// Open/closed state of the page sections, remembered per browser (a convenience only).
const SECTIONS_STORAGE_KEY = 'sky_observer_user_photos_sections_v1';
const DEFAULT_OPEN_SECTIONS = { folder: true, solving: true, display: true, photos: true };
const readOpenSections = () => {
    try {
        const saved = JSON.parse(window.localStorage?.getItem(SECTIONS_STORAGE_KEY) || '{}');
        const merged = { ...DEFAULT_OPEN_SECTIONS };
        for (const key of Object.keys(merged)) {
            if (typeof saved[key] === 'boolean') merged[key] = saved[key];
        }
        return merged;
    } catch (err) {
        console.warn('Could not read saved Photos page sections:', err);
        return { ...DEFAULT_OPEN_SECTIONS };
    }
};
const openSections = ref(readOpenSections());
watch(
    openSections,
    (next) => {
        try {
            window.localStorage?.setItem(SECTIONS_STORAGE_KEY, JSON.stringify(next));
        } catch (err) {
            console.warn('Could not save Photos page sections:', err);
        }
    },
    { deep: true }
);

const activeFolderBasename = computed(() => {
    const raw = String(userImagesFolder.value || '').trim();
    if (!raw) return '';
    const parts = raw.split(/[\\/]/).filter(Boolean);
    return parts.length > 0 ? parts[parts.length - 1] : raw;
});

// Which solver cards show their setup fields; solvers that are not ready open automatically.
const expandedSolvers = ref({ astap: false, skyshot: false, astrometry_net: false });

const solverForm = ref({
    astap_path: '',
    skyshot_path: '',
    skyshot_index_path: '',
    astrometry_api_key: '',
    astrometry_api_url: 'https://nova.astrometry.net',
    timeout_sec: 120
});

const editForm = ref({
    label: '',
    ra: 0,
    dec: 0,
    fov_w: 1.5,
    fov_h: 1.0,
    rotation_deg: 0,
    flip_x: false
});

onMounted(async () => {
    ensureUserImagesLoaded();
    fetchSkyshotIndexStatus();
    fetchAstapDownloadStatus();
    folderInput.value = userImagesSourceMode.value === 'local' ? userImagesFolder.value : '';
    const st = await fetchPlateSolverStatus();
    if (st?.config) {
        solverForm.value.astap_path = st.config.astap_path || '';
        solverForm.value.skyshot_path = st.config.skyshot_path || '';
        solverForm.value.skyshot_index_path = st.config.skyshot_index_path || '';
        solverForm.value.astrometry_api_url =
            st.config.astrometry_api_url || 'https://nova.astrometry.net';
        solverForm.value.timeout_sec = st.config.timeout_sec || 120;
        solverForm.value.astrometry_api_key = '';
    }
    expandedSolvers.value = {
        astap: !astapReady.value,
        skyshot: !skyshotReady.value,
        astrometry_net: !astrometryReady.value
    };
});

watch(userImagesFolder, (next) => {
    if (userImagesSourceMode.value === 'local') {
        folderInput.value = next || '';
    }
});

// "Removed" images stay on disk but are hidden from this list and the Sky View;
// "disabled" (visible: false) images stay listed but are skipped by batch solving.
const activeUserImages = computed(() => userSkyImages.value.filter((it) => !it.removed));
const removedCount = computed(() => userSkyImages.value.length - activeUserImages.value.length);
const listedUserImages = computed(() =>
    showRemovedImages.value ? userSkyImages.value : activeUserImages.value
);
watch(removedCount, (n) => {
    if (n === 0) showRemovedImages.value = false;
});

const batchSolveTargets = computed(() =>
    activeUserImages.value.filter((it) => it.visible && (!it.mapped || it.needs_review))
);
const unmappedCount = computed(() => batchSolveTargets.value.length);

const astapReady = computed(() => Boolean(plateSolverStatus.value?.astap?.available));
const skyshotReady = computed(() => Boolean(plateSolverStatus.value?.skyshot?.available));
const astrometryReady = computed(() => Boolean(plateSolverStatus.value?.astrometry_net?.available));

const handleSaveSolverSettings = async () => {
    const payload = {
        astap_path: solverForm.value.astap_path,
        skyshot_path: solverForm.value.skyshot_path,
        skyshot_index_path: solverForm.value.skyshot_index_path,
        astrometry_api_url: solverForm.value.astrometry_api_url,
        timeout_sec: solverForm.value.timeout_sec
    };
    if (solverForm.value.astrometry_api_key.trim()) {
        payload.astrometry_api_key = solverForm.value.astrometry_api_key.trim();
    }
    const res = await savePlateSolverSettings(payload);
    if (res.ok) {
        solverForm.value.astrometry_api_key = '';
    }
    fetchSkyshotIndexStatus();
    fetchAstapDownloadStatus();
};

const formatMB = (bytes) => `${Math.round((Number(bytes) || 0) / 1e6)} MB`;

// In-app downloads, shown inside the matching solver card.
const solverDownloads = computed(() => {
    const rows = {};
    const astap = astapDownloadStatus.value;
    if (astap) {
        rows.astap = {
            status: astap,
            title: `ASTAP + ${astap.database} star database`,
            description:
                `Downloads ASTAP and its ${astap.database} star database (for fields of about 0.2°–6°) ` +
                `from SourceForge into ${astap.dest} and verifies their checksums.`,
            downloadingText: 'Downloading ASTAP…',
            installingText: 'Unpacking ASTAP star database…',
            installedText: '✓ ASTAP and star database installed',
            installedDetail: plateSolverStatus.value?.astap?.executable || '',
            buttonText: 'Download ASTAP',
            start: startAstapDownload,
            cancel: cancelAstapDownload
        };
    }
    const skyshot = skyshotIndexStatus.value;
    if (skyshot) {
        rows.skyshot = {
            status: skyshot,
            title: 'Skyshot index (model)',
            description:
                `Downloads the pinned "${skyshot.preset}" index into ${skyshot.index_root} and verifies its checksums. ` +
                'Index data is for non-commercial use (see LICENSE-DATA.txt in the bundle).',
            downloadingText: 'Downloading Skyshot index…',
            installingText: 'Verifying & installing Skyshot index…',
            installedText: '✓ Skyshot index installed',
            installedDetail: plateSolverStatus.value?.skyshot?.index_path || '',
            buttonText: 'Download Skyshot Index',
            start: startSkyshotIndexDownload,
            cancel: cancelSkyshotIndexDownload
        };
    }
    return rows;
});

// One card per solver: status, what it is good for, one-click install, and its path/key fields.
const solverCards = computed(() => {
    const st = plateSolverStatus.value || {};
    return [
        {
            key: 'astap',
            icon: '⚡',
            name: 'ASTAP',
            tag: 'Offline',
            ready: astapReady.value,
            missingText: 'Not found',
            summary: 'Solves stacks and FITS in ~1–2 s. Works best when the image scale is roughly known.',
            download: solverDownloads.value.astap || null,
            fields: [
                {
                    key: 'astap_path',
                    label: 'ASTAP executable / folder',
                    note: st.astap?.executable ? `Detected: ${st.astap.executable}` : '',
                    placeholder: 'Blank = auto-detect (e.g. C:\\Program Files\\ASTAP\\astap_cli.exe)',
                    type: 'text'
                }
            ]
        },
        {
            key: 'skyshot',
            icon: '🚀',
            name: 'Skyshot',
            tag: 'Offline',
            ready: skyshotReady.value,
            missingText: 'Not set up',
            summary: 'Blind-solves in milliseconds with no hints. Needs its ~840 MB index.',
            download: solverDownloads.value.skyshot || null,
            fields: [
                {
                    key: 'skyshot_path',
                    label: 'Skyshot executable / folder',
                    note: st.skyshot?.executable ? `Detected: ${st.skyshot.executable}` : '',
                    placeholder: 'Blank = PATH or ~/.cargo/bin/skyshot',
                    type: 'text'
                },
                {
                    key: 'skyshot_index_path',
                    label: 'Skyshot index folder',
                    note: st.skyshot?.index_path ? '✓ Found' : '',
                    placeholder: 'e.g. ~/skyshot/data/skyshot-full-2026.10.17.2',
                    type: 'text'
                }
            ]
        },
        {
            key: 'astrometry_net',
            icon: '🌐',
            name: 'Astrometry.net',
            tag: 'Online',
            ready: astrometryReady.value,
            missingText: 'No API key',
            summary: 'Blind-solves heavily edited or cropped JPEGs. Get a free API key at nova.astrometry.net.',
            download: null,
            canClearKey: Boolean(st.config?.has_astrometry_api_key),
            fields: [
                {
                    key: 'astrometry_api_key',
                    label: 'API key',
                    note: st.config?.has_astrometry_api_key ? '✓ Saved' : '',
                    placeholder: st.config?.has_astrometry_api_key
                        ? '•••••••• (enter new key to replace)'
                        : 'Paste free API key from nova.astrometry.net',
                    type: 'password'
                },
                {
                    key: 'astrometry_api_url',
                    label: 'Server URL',
                    note: '',
                    placeholder: 'https://nova.astrometry.net or http://127.0.0.1:8080',
                    type: 'text'
                }
            ]
        }
    ];
});

const readySolverCount = computed(() => solverCards.value.filter((c) => c.ready).length);

const toggleSolverExpanded = (key) => {
    expandedSolvers.value = { ...expandedSolvers.value, [key]: !expandedSolvers.value[key] };
};

const handleClearAstrometryKey = async () => {
    await savePlateSolverSettings({ astrometry_api_key: '' });
    solverForm.value.astrometry_api_key = '';
};

const SOLVER_NOT_READY = {
    astap: [
        'Local ASTAP was not found. Use "Download ASTAP" in the Plate Solving section, or set the path to an existing ASTAP install.',
        'ASTAP Not Configured'
    ],
    skyshot: [
        'Skyshot needs its executable and its index. Use "Download Skyshot Index" in the Plate Solving section (and set the executable path if Skyshot was not detected).',
        'Skyshot Not Configured'
    ],
    astrometry_net: [
        'Enter your free nova.astrometry.net API key (or local ansvr URL) in the Plate Solving section.',
        'Astrometry.net Key Required'
    ]
};

const ensureSolverReady = (solverName) => {
    const card = solverCards.value.find((c) => c.key === solverName);
    if (card?.ready) return true;
    // Open that solver's setup and bring it into view so the fix is one click away.
    openSections.value.solving = true;
    expandedSolvers.value = { ...expandedSolvers.value, [solverName]: true };
    nextTick(() => {
        pageRootRef.value
            ?.querySelector(`[data-solver="${solverName}"]`)
            ?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    });
    const [msg, title] = SOLVER_NOT_READY[solverName] || ['Solver is not configured.', 'Solver Not Ready'];
    pushErrorToast(msg, title);
    return false;
};

const handleSolveSingle = async (item, solverName) => {
    if (!ensureSolverReady(solverName)) return;
    await solveUserSkyImage(item, solverName);
};

const handleBatchSolve = (solverName) => {
    if (isBatchSolvingUserImages.value) {
        cancelBatchSolveUserImages();
        return;
    }
    const targets = batchSolveTargets.value.slice();
    if (targets.length === 0) return;
    if (!ensureSolverReady(solverName)) return;
    batchSolveUserSkyImages(targets, solverName);
};

const handleStartVisualAlign = (item) => {
    const fallbackRa = Number.isFinite(Number(props.selectedObject?.ra))
        ? Number(props.selectedObject.ra)
        : 83.822;
    const fallbackDec = Number.isFinite(Number(props.selectedObject?.dec))
        ? Number(props.selectedObject.dec)
        : -5.391;
    startInteractivePhotoAlignment(item, {
        fallbackRa,
        fallbackDec,
        settings: props.settings
    });
};

const triggerBrowserFolderInput = () => {
    if (browserDirInputRef.value) {
        browserDirInputRef.value.value = '';
        browserDirInputRef.value.click();
    }
};

const handlePickFolder = async () => {
    const res = await pickNativeUserImagesFolder();
    if (!res.supported) {
        triggerBrowserFolderInput();
    }
};

const handleApplyTypedPath = async () => {
    const trimmed = folderInput.value.trim();
    if (!trimmed) {
        await clearUserImagesFolder();
        return;
    }
    await setUserImagesFolderPath(trimmed);
};

const handleBrowserFilesSelected = async (evt) => {
    const files = evt.target?.files;
    if (!files || files.length === 0) return;
    await loadUserImagesFromBrowserFiles(files, props.settings, props.objects);
};

const formatSourceBadge = (item) => {
    const src = item.meta_source || 'unmapped';
    if (src === 'astap_solved') return { text: 'ASTAP Solved', cls: 'solved' };
    if (src === 'skyshot_solved') return { text: 'Skyshot Solved', cls: 'solved' };
    if (src === 'astrometry_solved') return { text: 'Astrometry.net', cls: 'solved' };
    if (src === 'fits_wcs') return { text: 'FITS WCS', cls: 'solved' };
    if (src === 'avm_xmp' || src === 'sidecar_xmp') return { text: 'AVM / XMP', cls: 'solved' };
    if (src === 'sidecar_wcs') return { text: '.WCS Sidecar', cls: 'solved' };
    if (src === 'astap_ini') return { text: 'ASTAP .INI', cls: 'solved' };
    if (src === 'fits_header') return { text: 'FITS Header', cls: 'approx' };
    if (src === 'filename') return { text: 'Filename Match', cls: 'approx' };
    if (src === 'manual') return { text: 'Manual', cls: 'manual' };
    return { text: 'Needs Coords / FOV', cls: 'unmapped' };
};

const computeDefaultRigFovForImage = (item) => {
    const sFov = computeSensorFov(props.settings?.telescope, props.settings?.camera);
    const aspect =
        item?.width_px > 0 && item?.height_px > 0 ? item.width_px / item.height_px : 1.5;
    if (sFov.w > 0 && sFov.h > 0) {
        const major = Math.max(sFov.w, sFov.h);
        if (aspect >= 1.0) {
            return { w: Number(major.toFixed(4)), h: Number((major / aspect).toFixed(4)) };
        }
        return { w: Number((major * aspect).toFixed(4)), h: Number(major.toFixed(4)) };
    }
    return {
        w: 1.5,
        h: Number((1.5 / Math.max(aspect, 0.2)).toFixed(4))
    };
};

const startEditing = (item) => {
    if (editingId.value === item.id) {
        editingId.value = null;
        return;
    }
    const defFov = computeDefaultRigFovForImage(item);
    editingId.value = item.id;
    targetSearchQuery.value = '';
    editForm.value = {
        label: item.label || item.filename || '',
        ra: Number.isFinite(Number(item.ra)) ? Number(Number(item.ra).toFixed(5)) : 0,
        dec: Number.isFinite(Number(item.dec)) ? Number(Number(item.dec).toFixed(5)) : 0,
        fov_w: Number.isFinite(Number(item.fov_w)) && Number(item.fov_w) > 0 ? Number(Number(item.fov_w).toFixed(4)) : defFov.w,
        fov_h: Number.isFinite(Number(item.fov_h)) && Number(item.fov_h) > 0 ? Number(Number(item.fov_h).toFixed(4)) : defFov.h,
        rotation_deg: Number.isFinite(Number(item.rotation_deg)) ? Number(Number(item.rotation_deg).toFixed(2)) : 0,
        flip_x: Boolean(item.flip_x)
    };
};

const applyRigFovToEdit = (item) => {
    const defFov = computeDefaultRigFovForImage(item);
    editForm.value.fov_w = defFov.w;
    editForm.value.fov_h = defFov.h;
};

const applyVerticalFlipToEdit = () => {
    // Flipping vertically in 2D equals rotating 180 deg + toggling horizontal parity
    editForm.value.rotation_deg = Number((((Number(editForm.value.rotation_deg) || 0) + 180) % 360).toFixed(2));
    editForm.value.flip_x = !editForm.value.flip_x;
};

const matchingCatalogTargets = computed(() => {
    const q = targetSearchQuery.value.trim().toLowerCase();
    if (q.length < 2 || !Array.isArray(props.objects)) return [];
    const qCompact = q.replace(/[\s_-]+/g, '');
    const hits = [];
    for (let i = 0; i < props.objects.length; i++) {
        const o = props.objects[i];
        if (!o?.name) continue;
        const nLow = o.name.toLowerCase();
        const cLow = o.common_name && o.common_name !== 'N/A' ? String(o.common_name).toLowerCase() : '';
        if (
            nLow.includes(q) ||
            nLow.replace(/[\s_-]+/g, '').includes(qCompact) ||
            cLow.includes(q)
        ) {
            hits.push(o);
            if (hits.length >= 8) break;
        }
    }
    return hits;
});

const pickCatalogTargetForEdit = (catObj) => {
    editForm.value.ra = Number(parseFloat(catObj.ra).toFixed(5));
    editForm.value.dec = Number(parseFloat(catObj.dec).toFixed(5));
    if (!editForm.value.label || editForm.value.label === editingId.value) {
        editForm.value.label = catObj.name;
    }
    targetSearchQuery.value = '';
};

const saveEdit = async (item) => {
    const ra = Number(editForm.value.ra);
    const dec = Number(editForm.value.dec);
    const fovW = Number(editForm.value.fov_w);
    const fovH = Number(editForm.value.fov_h);
    const rot = Number(editForm.value.rotation_deg) || 0;

    if (!Number.isFinite(ra) || !Number.isFinite(dec) || dec < -90 || dec > 90) {
        pushErrorToast('Please enter valid RA (0–360°) and Dec (-90° to +90°) coordinates.', 'Invalid Coordinates');
        return;
    }
    if (!Number.isFinite(fovW) || !Number.isFinite(fovH) || fovW <= 0.005 || fovH <= 0.005) {
        pushErrorToast('FOV Width and Height must be greater than 0.005°.', 'Invalid FOV');
        return;
    }

    const ok = await updateUserImageOverride(item, {
        label: editForm.value.label,
        ra,
        dec,
        fov_w: fovW,
        fov_h: fovH,
        rotation_deg: rot,
        flip_x: Boolean(editForm.value.flip_x),
        visible: true
    });
    if (ok) {
        editingId.value = null;
    }
};

const resetEditToAuto = async (item) => {
    const ok = await updateUserImageOverride(item, { reset_manual: true });
    if (ok) {
        editingId.value = null;
    }
};

const handleLocatePhoto = (item) => {
    if (!item?.mapped) return;
    if (!item.visible) {
        updateUserImageOverride(item, { visible: true });
    }
    showUserImages.value = true;
    const zoomFov = Math.max(1.2, Math.min(95.0, Math.max(item.fov_w, item.fov_h) * 2.8));
    locateInSkyView(item.ra, item.dec, item.label || item.filename, zoomFov);
    revealSkyViewFromUserPhotosPage();
};

const handleTogglePhotoVisible = (item) => {
    updateUserImageOverride(item, { visible: !item.visible });
};

const handleRemovePhoto = (item) => {
    if (editingId.value === item.id) editingId.value = null;
    updateUserImageOverride(item, { removed: true });
};

const handleRestorePhoto = (item) => {
    updateUserImageOverride(item, { removed: false });
};
</script>

<template>
    <div ref="pageRootRef" class="uimg-page">
        <!-- Master switch for the whole photo layer -->
        <label class="show-photos-bar" :class="{ on: showUserImages }">
            <input type="checkbox" class="show-photos-input" v-model="showUserImages" />
            <span class="show-photos-switch" aria-hidden="true"></span>
            <span class="show-photos-text">
                <strong>Show my photos on Sky View</strong>
                <span class="mini-lbl">{{ mappedUserSkyImages.length }} placed on the sky</span>
            </span>
        </label>

        <p class="uimg-intro">
            Map a folder of your astrophotography onto the Sky View. Photos with WCS / AVM / FITS / ASTAP data place
            themselves; plate-solve or ✥ align the rest.
        </p>

        <input
            ref="browserDirInputRef"
            type="file"
            webkitdirectory
            directory
            multiple
            class="hidden-file-input"
            @change="handleBrowserFilesSelected"
        />

        <!-- Folder Selection -->
        <CollapsibleSection v-model:open="openSections.folder" title="📁 Photo Folder">
            <template #badge>
                <span class="section-badge" :title="userImagesFolder">{{ activeFolderBasename || 'None selected' }}</span>
            </template>
            <div class="folder-actions-row">
                <button
                    type="button"
                    class="uimg-btn primary"
                    :disabled="isLoadingUserImages"
                    @click="handlePickFolder"
                    title="Open native OS folder picker (falls back to browser folder picker if remote)"
                >
                    📁 {{ isLoadingUserImages ? userImagesScanLabel : 'Select Folder…' }}
                </button>
                <button
                    type="button"
                    class="uimg-btn"
                    :disabled="isLoadingUserImages"
                    @click="triggerBrowserFolderInput"
                    title="Select a local client folder via browser file access"
                >
                    🌐 Browser Folder
                </button>
                <button
                    v-if="userImagesSourceMode === 'local' && userImagesFolder"
                    type="button"
                    class="uimg-btn"
                    :disabled="isLoadingUserImages"
                    @click="refreshUserImages(true)"
                    title="Rescan active folder for new or updated files"
                >
                    ↻ Rescan
                </button>
                <button
                    v-if="userImagesFolder || userSkyImages.length > 0"
                    type="button"
                    class="uimg-btn danger"
                    :disabled="isLoadingUserImages"
                    @click="clearUserImagesFolder"
                    title="Clear configured photo folder"
                >
                    ✕ Clear
                </button>
            </div>

            <div class="path-input-row">
                <input
                    type="text"
                    v-model="folderInput"
                    placeholder="Or paste a folder path (e.g. D:\Astro\Finished)…"
                    class="uimg-input"
                    @keyup.enter="handleApplyTypedPath"
                />
                <button
                    type="button"
                    class="uimg-btn"
                    :disabled="isLoadingUserImages || !folderInput.trim()"
                    @click="handleApplyTypedPath"
                >
                    Load Path
                </button>
            </div>

            <div class="uimg-hint">
                Supports <code>.jpg</code>, <code>.png</code>, <code>.webp</code>, <code>.tif/.tiff</code>, and <code>.fits/.fit</code>.
                Reads embedded <strong>AVM / XMP</strong> (PixInsight, AstroBin), <strong>FITS WCS</strong> headers, and <strong>.wcs / ASTAP .ini</strong> sidecars.
            </div>
        </CollapsibleSection>

        <!-- Plate Solving Setup -->
        <CollapsibleSection v-model:open="openSections.solving" title="🎯 Plate Solving">
            <template #badge>
                <span class="solver-ready-count" :class="{ ok: readySolverCount > 0 }">
                    {{ readySolverCount }} of {{ solverCards.length }} ready
                </span>
            </template>
            <p class="uimg-hint">
                Solvers find the exact position, scale and rotation of photos without usable metadata.
                Set up at least one, then use the solve buttons on each photo or "Solve Unmapped" below.
            </p>

            <div
                v-for="card in solverCards"
                :key="card.key"
                class="solver-card"
                :class="{ ready: card.ready, open: expandedSolvers[card.key] }"
                :data-solver="card.key"
            >
                <button
                    type="button"
                    class="solver-card-head"
                    :aria-expanded="expandedSolvers[card.key]"
                    @click="toggleSolverExpanded(card.key)"
                >
                    <span class="solver-card-icon">{{ card.icon }}</span>
                    <span class="solver-card-name">{{ card.name }}</span>
                    <span class="solver-tag">{{ card.tag }}</span>
                    <span class="solver-pill" :class="{ ready: card.ready }">
                        {{ card.ready ? '✓ Ready' : card.missingText }}
                    </span>
                    <span class="solver-chevron" aria-hidden="true">{{ expandedSolvers[card.key] ? '▾' : '▸' }}</span>
                </button>

                <div v-if="expandedSolvers[card.key]" class="solver-card-body">
                    <p class="uimg-hint">{{ card.summary }}</p>

                    <div v-if="card.download" class="solver-dl-row">
                        <template v-if="card.download.status.state === 'running'">
                            <div class="solver-dl-text">
                                <strong>
                                    {{ card.download.status.phase === 'installing' ? card.download.installingText : card.download.downloadingText }}
                                </strong>
                                <span v-if="card.download.status.phase !== 'installing'" class="mini-lbl">
                                    {{ formatMB(card.download.status.bytes_done) }} / {{ formatMB(card.download.status.bytes_total) }}
                                    ({{ Math.floor(card.download.status.percent) }}%)
                                </span>
                            </div>
                            <div
                                class="solver-dl-progress"
                                role="progressbar"
                                :aria-label="`${card.download.title} download progress`"
                                :aria-valuenow="Math.floor(card.download.status.percent)"
                                aria-valuemin="0"
                                aria-valuemax="100"
                            >
                                <div
                                    class="solver-dl-progress-fill"
                                    :class="{ indeterminate: card.download.status.phase === 'installing' }"
                                    :style="{ width: `${card.download.status.phase === 'installing' ? 100 : card.download.status.percent}%` }"
                                ></div>
                            </div>
                            <button type="button" class="uimg-btn compact danger" @click="card.download.cancel">
                                Cancel
                            </button>
                        </template>
                        <template v-else-if="card.download.status.installed">
                            <span class="solver-dl-text">
                                <strong>{{ card.download.installedText }}</strong>
                                <span v-if="card.download.installedDetail" class="mini-lbl">{{ card.download.installedDetail }}</span>
                            </span>
                        </template>
                        <template v-else>
                            <div class="solver-dl-text">
                                <strong>{{ card.download.title }}</strong>
                                <span v-if="card.download.status.unavailable_reason" class="mini-lbl">
                                    {{ card.download.status.unavailable_reason }}
                                </span>
                                <span v-else class="mini-lbl">{{ card.download.description }}</span>
                                <span
                                    v-if="card.download.status.state === 'error' || card.download.status.state === 'cancelled'"
                                    class="mini-lbl"
                                    :class="{ 'error-note': card.download.status.state === 'error' }"
                                >
                                    {{ card.download.status.message }}
                                </span>
                            </div>
                            <button
                                type="button"
                                class="uimg-btn primary compact"
                                :disabled="!card.download.status.can_download"
                                @click="card.download.start"
                            >
                                ⬇ {{ card.download.buttonText }}<template v-if="card.download.status.download_size_bytes"> ({{ formatMB(card.download.status.download_size_bytes) }})</template>
                            </button>
                        </template>
                    </div>

                    <div v-for="field in card.fields" :key="field.key" class="solver-field">
                        <label class="mini-lbl" :for="`solver-field-${field.key}`">
                            {{ field.label }}
                            <span v-if="field.note" class="detected-note">({{ field.note }})</span>
                        </label>
                        <input
                            :id="`solver-field-${field.key}`"
                            :type="field.type"
                            v-model="solverForm[field.key]"
                            :placeholder="field.placeholder"
                            class="uimg-input compact"
                            autocomplete="off"
                            @keyup.enter="handleSaveSolverSettings"
                        />
                    </div>

                    <div class="solver-card-actions">
                        <button
                            v-if="card.canClearKey"
                            type="button"
                            class="uimg-btn compact danger"
                            @click="handleClearAstrometryKey"
                        >
                            Clear Key
                        </button>
                        <button
                            type="button"
                            class="uimg-btn primary compact"
                            @click="handleSaveSolverSettings"
                        >
                            ✓ Save
                        </button>
                    </div>
                </div>
            </div>
        </CollapsibleSection>

        <!-- Sky View Display -->
        <CollapsibleSection v-model:open="openSections.display" title="🌌 Display">
            <template #badge>
                <span class="section-badge">
                    {{ userImagesBlendMode === 'screen' ? 'Screen' : 'Normal' }} · {{ Math.round(userImagesOpacity * 100) }}%
                </span>
            </template>
            <label class="inline-check" :class="{ disabled: !showUserImages }">
                <input type="checkbox" v-model="showUserImageBorders" :disabled="!showUserImages" />
                <span>Frame borders &amp; labels</span>
            </label>
            <div class="layer-bar" :class="{ disabled: !showUserImages }">
                <div class="blend-group">
                    <span class="mini-lbl">Blend:</span>
                    <button
                        type="button"
                        class="mini-seg"
                        :class="{ active: userImagesBlendMode === 'normal' }"
                        :aria-pressed="userImagesBlendMode === 'normal'"
                        :disabled="!showUserImages"
                        title="Opaque/alpha overlay directly on top of the sky survey"
                        @click="userImagesBlendMode = 'normal'"
                    >
                        Normal
                    </button>
                    <button
                        type="button"
                        class="mini-seg"
                        :class="{ active: userImagesBlendMode === 'screen' }"
                        :aria-pressed="userImagesBlendMode === 'screen'"
                        :disabled="!showUserImages"
                        title="Screen-blend photos smoothly into the dark night sky"
                        @click="userImagesBlendMode = 'screen'"
                    >
                        Screen
                    </button>
                </div>
                <div class="opacity-group">
                    <span class="mini-lbl">Opacity {{ Math.round(userImagesOpacity * 100) }}%</span>
                    <input
                        type="range"
                        min="0.1"
                        max="1"
                        step="0.05"
                        v-model.number="userImagesOpacity"
                        :disabled="!showUserImages"
                        class="opacity-slider"
                        aria-label="Photo opacity"
                    />
                </div>
            </div>
        </CollapsibleSection>

        <!-- Discovered Images List -->
        <CollapsibleSection v-model:open="openSections.photos" title="🖼 Photos">
            <template #badge>
                <span class="section-badge">{{ mappedUserSkyImages.length }} placed · {{ activeUserImages.length }} total</span>
            </template>
            <div v-if="removedCount > 0 || unmappedCount > 0" class="list-header-row">
                <label v-if="removedCount > 0" class="inline-check removed-toggle">
                    <input type="checkbox" v-model="showRemovedImages" />
                    <span>Show removed ({{ removedCount }})</span>
                </label>
                <div v-if="unmappedCount > 0" class="batch-solve-bar">
                    <button
                        type="button"
                        class="uimg-btn compact"
                        @click="handleBatchSolve('astap')"
                        :title="isBatchSolvingUserImages ? 'Stop batch solving' : 'Solve unmapped/estimated images offline with local ASTAP'"
                    >
                        {{ isBatchSolvingUserImages ? '🛑 Stop Batch' : `⚡ Solve Unmapped via ASTAP (${unmappedCount})` }}
                    </button>
                    <button
                        v-if="!isBatchSolvingUserImages"
                        type="button"
                        class="uimg-btn compact"
                        @click="handleBatchSolve('astrometry_net')"
                        title="Blind-solve unmapped/estimated images online with Astrometry.net"
                    >
                        🌐 Solve via Astrometry.net
                    </button>
                    <button
                        v-if="!isBatchSolvingUserImages"
                        type="button"
                        class="uimg-btn compact"
                        @click="handleBatchSolve('skyshot')"
                        title="Blind-solve unmapped/estimated images offline with Skyshot"
                    >
                        🚀 Solve via Skyshot
                    </button>
                </div>
            </div>

            <div v-if="isLoadingUserImages && userSkyImages.length === 0" class="empty-note" aria-live="polite">
                {{ userImagesScanLabel }} First scans convert FITS/TIFF files to previews; later scans reuse them.
            </div>
            <div v-else-if="userSkyImages.length === 0" class="empty-note">
                No photo folder loaded yet. Select a folder above to project your astrophotography onto the Sky View.
            </div>
            <div v-else-if="listedUserImages.length === 0" class="empty-note">
                All images in this folder are removed. Tick "Show removed" to restore them.
            </div>

            <div v-else class="photo-rows">
                <div
                    v-for="img in listedUserImages"
                    :key="img.id"
                    class="photo-card"
                    :class="{ muted: !img.visible || !img.mapped || img.removed }"
                >
                    <div class="photo-main-row">
                        <img
                            :src="img.url"
                            :alt="img.label"
                            class="photo-thumb"
                            loading="lazy"
                        />
                        <div class="photo-meta">
                            <div class="photo-title-line">
                                <span class="photo-name" :title="img.filename">{{ img.label || img.filename }}</span>
                                <span
                                    class="meta-badge"
                                    :class="formatSourceBadge(img).cls"
                                >
                                    {{ formatSourceBadge(img).text }}
                                </span>
                            </div>
                            <div v-if="img.mapped" class="photo-coords">
                                RA {{ Number(img.ra).toFixed(3) }}° · Dec {{ Number(img.dec).toFixed(3) }}° ·
                                FOV {{ Number(img.fov_w).toFixed(2) }}° × {{ Number(img.fov_h).toFixed(2) }}° ·
                                PA {{ Number(img.rotation_deg || 0).toFixed(1) }}°<template v-if="img.flip_x"> · Mirrored</template>
                            </div>
                            <div v-else class="photo-coords missing">
                                {{ img.filename }} ({{ img.width_px }}×{{ img.height_px }} px) — No WCS/AVM header found
                            </div>
                        </div>

                        <div v-if="img.removed" class="photo-actions">
                            <span class="meta-badge unmapped">Removed</span>
                            <button
                                type="button"
                                class="row-btn"
                                title="Put this image back in the list and on the Sky View"
                                @click="handleRestorePhoto(img)"
                            >
                                ↩ Restore
                            </button>
                        </div>
                        <div v-else class="photo-actions">
                            <button
                                type="button"
                                class="row-btn align"
                                title="Visually drag, rotate, and scale this image directly against the stars on the Sky View"
                                @click="handleStartVisualAlign(img)"
                            >
                                ✥ Align
                            </button>
                            <button
                                type="button"
                                class="row-btn solve"
                                :disabled="Boolean(solvingImageIds[img.id])"
                                title="Plate-solve offline with local ASTAP CLI"
                                @click="handleSolveSingle(img, 'astap')"
                            >
                                {{ solvingImageIds[img.id] === 'astap' ? '⟳ ASTAP…' : '⚡ ASTAP' }}
                            </button>
                            <button
                                type="button"
                                class="row-btn solve"
                                :disabled="Boolean(solvingImageIds[img.id])"
                                title="Fast offline blind plate-solve with Skyshot"
                                @click="handleSolveSingle(img, 'skyshot')"
                            >
                                {{ solvingImageIds[img.id] === 'skyshot' ? '⟳ Skyshot…' : '🚀 Skyshot' }}
                            </button>
                            <button
                                type="button"
                                class="row-btn solve"
                                :disabled="Boolean(solvingImageIds[img.id])"
                                title="Blind plate-solve edited/cropped image via Astrometry.net API"
                                @click="handleSolveSingle(img, 'astrometry_net')"
                            >
                                {{ solvingImageIds[img.id] === 'astrometry_net' ? '⟳ Nova…' : '🌐 Nova' }}
                            </button>
                            <button
                                v-if="img.mapped"
                                type="button"
                                class="row-btn locate"
                                title="Open Sky View centered on this image"
                                @click="handleLocatePhoto(img)"
                            >
                                ⌖
                            </button>
                            <button
                                type="button"
                                class="row-btn"
                                :class="{ active: editingId === img.id }"
                                title="Edit coordinates, FOV, rotation, or parity numerically"
                                @click="startEditing(img)"
                            >
                                ✎
                            </button>
                            <button
                                type="button"
                                class="row-btn"
                                :class="{ active: img.visible }"
                                :title="img.visible ? 'Disable: hide from Sky View and skip in batch solving' : 'Enable: show on Sky View'"
                                :aria-label="img.visible ? 'Disable image' : 'Enable image'"
                                @click="handleTogglePhotoVisible(img)"
                            >
                                {{ img.visible ? '👁' : '🚫' }}
                            </button>
                            <button
                                type="button"
                                class="row-btn remove"
                                title="Remove from this list and the Sky View (the file stays on disk; restore via Show removed)"
                                aria-label="Remove image"
                                @click="handleRemovePhoto(img)"
                            >
                                🗑
                            </button>
                        </div>
                    </div>

                    <!-- Inline Alignment / Coordinate Override Editor -->
                    <div v-if="editingId === img.id && !img.removed" class="photo-edit-drawer">
                        <div class="edit-top-helpers">
                            <div class="target-lookup-wrap">
                                <input
                                    type="text"
                                    v-model="targetSearchQuery"
                                    placeholder="Quick-fill RA/Dec from catalog target (e.g. M 31, NGC 7000)..."
                                    class="uimg-input compact"
                                />
                                <div v-if="matchingCatalogTargets.length > 0" class="lookup-dropdown">
                                    <button
                                        v-for="cat in matchingCatalogTargets"
                                        :key="cat.name"
                                        type="button"
                                        class="lookup-option"
                                        @click="pickCatalogTargetForEdit(cat)"
                                    >
                                        <strong>{{ cat.name }}</strong>
                                        <span v-if="cat.common_name && cat.common_name !== 'N/A'"> · {{ cat.common_name }}</span>
                                        <span class="lookup-coords">
                                            ({{ Number(cat.ra).toFixed(2) }}°, {{ Number(cat.dec).toFixed(2) }}°)
                                        </span>
                                    </button>
                                </div>
                            </div>
                            <button
                                type="button"
                                class="uimg-btn compact"
                                @click="applyRigFovToEdit(img)"
                                title="Calculate FOV from your active telescope focal length & camera sensor"
                            >
                                🔭 Use Rig FOV
                            </button>
                        </div>

                        <div class="edit-grid">
                            <div class="col-span-2">
                                <label class="mini-lbl">Display Label</label>
                                <input type="text" v-model="editForm.label" class="uimg-input compact" />
                            </div>
                            <div>
                                <label class="mini-lbl">Center RA (°)</label>
                                <input type="number" step="0.001" min="0" max="360" v-model.number="editForm.ra" class="uimg-input compact" />
                            </div>
                            <div>
                                <label class="mini-lbl">Center Dec (°)</label>
                                <input type="number" step="0.001" min="-90" max="90" v-model.number="editForm.dec" class="uimg-input compact" />
                            </div>
                            <div>
                                <label class="mini-lbl">FOV Width (°)</label>
                                <input type="number" step="0.01" min="0.01" max="170" v-model.number="editForm.fov_w" class="uimg-input compact" />
                            </div>
                            <div>
                                <label class="mini-lbl">FOV Height (°)</label>
                                <input type="number" step="0.01" min="0.01" max="170" v-model.number="editForm.fov_h" class="uimg-input compact" />
                            </div>
                            <div>
                                <label class="mini-lbl">Rotation / PA (° E of N)</label>
                                <input type="number" step="0.1" v-model.number="editForm.rotation_deg" class="uimg-input compact" />
                            </div>
                            <div class="parity-controls">
                                <label class="inline-check">
                                    <input type="checkbox" v-model="editForm.flip_x" />
                                    <span>Flip H (Mirror)</span>
                                </label>
                                <button
                                    type="button"
                                    class="uimg-btn compact"
                                    @click="applyVerticalFlipToEdit"
                                    title="Flip image vertically (adds 180° rotation + toggles horizontal mirror)"
                                >
                                    ⇅ Flip V
                                </button>
                            </div>
                        </div>

                        <div class="edit-footer">
                            <button
                                type="button"
                                class="uimg-btn primary compact"
                                @click="saveEdit(img)"
                            >
                                ✓ Save Placement
                            </button>
                            <button
                                v-if="img.meta_source === 'manual'"
                                type="button"
                                class="uimg-btn compact"
                                @click="resetEditToAuto(img)"
                            >
                                ↺ Reset to Auto WCS
                            </button>
                            <button
                                type="button"
                                class="uimg-btn compact"
                                @click="editingId = null"
                            >
                                Cancel
                            </button>
                        </div>
                    </div>
                </div>
            </div>
        </CollapsibleSection>
    </div>
</template>

<style scoped>
.hidden-file-input {
    display: none;
}

.uimg-page {
    display: flex;
    flex-direction: column;
    gap: 12px;
    color: #e2e8f0;
}

.uimg-intro {
    margin: 0;
    font-size: 0.74rem;
    color: #94a3b8;
    line-height: 1.4;
}

.show-photos-bar {
    position: relative;
    display: flex;
    align-items: center;
    gap: 10px;
    margin: 0;
    padding: 10px 12px;
    border-radius: 6px;
    border: 1px solid #374151;
    background: #1f2937;
    cursor: pointer;
    transition: border-color 0.15s ease, background-color 0.15s ease;
}

.show-photos-bar:hover {
    border-color: #4b5563;
}

.show-photos-bar.on {
    border-color: rgba(45, 212, 191, 0.5);
    background: rgba(13, 148, 136, 0.16);
}

/* Visually hidden but still focusable/announced; the switch below draws it */
.show-photos-input {
    position: absolute;
    opacity: 0;
    width: 1px;
    height: 1px;
    margin: 0;
}

.show-photos-switch {
    position: relative;
    flex-shrink: 0;
    width: 34px;
    height: 18px;
    border-radius: 999px;
    background: #4b5563;
    transition: background-color 0.15s ease;
}

.show-photos-switch::after {
    content: '';
    position: absolute;
    top: 2px;
    left: 2px;
    width: 14px;
    height: 14px;
    border-radius: 50%;
    background: #e5e7eb;
    transition: transform 0.15s ease;
}

.show-photos-input:checked + .show-photos-switch {
    background: #14b8a6;
}

.show-photos-input:checked + .show-photos-switch::after {
    transform: translateX(16px);
}

.show-photos-input:focus-visible + .show-photos-switch {
    outline: 2px solid #2dd4bf;
    outline-offset: 2px;
}

.show-photos-text {
    display: flex;
    flex-direction: column;
    gap: 1px;
    font-size: 0.8rem;
    color: #f3f4f6;
}

@media (prefers-reduced-motion: reduce) {
    .show-photos-switch,
    .show-photos-switch::after {
        transition: none;
    }
}

.section-badge {
    font-size: 0.7rem;
    color: #94a3b8;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}

.folder-actions-row {
    display: flex;
    flex-wrap: wrap;
    gap: 7px;
}

.path-input-row {
    display: flex;
    gap: 7px;
}

.uimg-input {
    flex: 1;
    width: 100%;
    box-sizing: border-box;
    padding: 6px 9px;
    margin: 0;
    border-radius: 6px;
    border: 1px solid rgba(148, 163, 184, 0.25);
    background: #090e1a;
    color: #f1f5f9;
    font-size: 0.79rem;
}

.uimg-input.compact {
    padding: 5px 8px;
    font-size: 0.76rem;
}

.uimg-input:focus {
    outline: none;
    border-color: #2dd4bf;
}

.uimg-btn {
    padding: 6px 11px;
    margin: 0;
    border-radius: 6px;
    border: 1px solid rgba(148, 163, 184, 0.28);
    background: rgba(15, 23, 42, 0.85);
    color: #e2e8f0;
    font-size: 0.77rem;
    font-weight: 600;
    cursor: pointer;
    white-space: nowrap;
    transition: background-color 0.12s ease, border-color 0.12s ease;
}

.uimg-btn.compact {
    padding: 4px 9px;
    font-size: 0.73rem;
}

.uimg-btn:hover:not(:disabled) {
    background: rgba(30, 41, 59, 0.95);
    border-color: rgba(148, 163, 184, 0.5);
}

.uimg-btn.primary {
    background: rgba(13, 148, 136, 0.34);
    border-color: rgba(45, 212, 191, 0.58);
    color: #ccfbf1;
}

.uimg-btn.primary:hover:not(:disabled) {
    background: rgba(13, 148, 136, 0.52);
}

.uimg-btn.danger:hover:not(:disabled) {
    border-color: rgba(239, 68, 68, 0.6);
    color: #fca5a5;
}

.uimg-btn:disabled {
    opacity: 0.5;
    cursor: not-allowed;
}

.uimg-hint {
    font-size: 0.71rem;
    color: #94a3b8;
    line-height: 1.38;
}

.layer-bar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px 12px;
}

.layer-bar.disabled,
.inline-check.disabled {
    opacity: 0.5;
}

.inline-check {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    margin: 0;
    font-size: 0.76rem;
    color: #e2e8f0;
    cursor: pointer;
}

.inline-check input {
    margin: 0;
}

.mini-lbl {
    font-size: 0.71rem;
    color: #94a3b8;
    font-weight: 600;
}

.blend-group {
    display: inline-flex;
    align-items: center;
    gap: 4px;
}

.mini-seg {
    padding: 3px 8px;
    margin: 0;
    border-radius: 5px;
    border: 1px solid rgba(148, 163, 184, 0.24);
    background: #090e1a;
    color: #94a3b8;
    font-size: 0.71rem;
    cursor: pointer;
}

.mini-seg.active {
    background: rgba(13, 148, 136, 0.35);
    border-color: rgba(45, 212, 191, 0.6);
    color: #ccfbf1;
    font-weight: 600;
}

.opacity-group {
    display: inline-flex;
    align-items: center;
    gap: 7px;
}

.opacity-slider {
    width: 84px;
    margin: 0;
}

.list-header-row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
}


.empty-note {
    padding: 14px;
    border-radius: 8px;
    background: rgba(15, 23, 42, 0.6);
    border: 1px dashed rgba(148, 163, 184, 0.24);
    color: #94a3b8;
    font-size: 0.78rem;
    text-align: center;
}

.photo-rows {
    display: flex;
    flex-direction: column;
    gap: 7px;
}

.photo-card {
    background: rgba(15, 23, 42, 0.55);
    border: 1px solid rgba(148, 163, 184, 0.16);
    border-radius: 8px;
    padding: 8px 10px;
    transition: border-color 0.14s ease, box-shadow 0.14s ease;
}

.photo-card:hover {
    border-color: rgba(45, 212, 191, 0.35);
    box-shadow: 0 4px 12px rgba(0, 0, 0, 0.35);
}

.photo-card.muted {
    opacity: 0.68;
}

.photo-main-row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px 10px;
}

.photo-thumb {
    width: 44px;
    height: 34px;
    object-fit: cover;
    border-radius: 5px;
    background: #050912;
    border: 1px solid rgba(148, 163, 184, 0.25);
    flex-shrink: 0;
}

.photo-meta {
    flex: 1;
    min-width: 0;
}

.photo-title-line {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
}

.photo-name {
    font-size: 0.8rem;
    font-weight: 600;
    color: #f1f5f9;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    min-width: 0;
    max-width: 100%;
}

.meta-badge {
    font-size: 0.65rem;
    font-weight: 700;
    padding: 1px 6px;
    border-radius: 999px;
    letter-spacing: 0.02em;
}

.meta-badge.solved {
    background: rgba(16, 185, 129, 0.18);
    border: 1px solid rgba(16, 185, 129, 0.45);
    color: #6ee7b7;
}

.meta-badge.approx {
    background: rgba(245, 158, 11, 0.18);
    border: 1px solid rgba(245, 158, 11, 0.45);
    color: #fcd34d;
}

.meta-badge.manual {
    background: rgba(56, 189, 248, 0.18);
    border: 1px solid rgba(56, 189, 248, 0.45);
    color: #7dd3fc;
}

.meta-badge.unmapped {
    background: rgba(239, 68, 68, 0.16);
    border: 1px solid rgba(239, 68, 68, 0.4);
    color: #fca5a5;
}

.photo-coords {
    font-size: 0.7rem;
    color: #94a3b8;
    margin-top: 2px;
}

.photo-coords.missing {
    color: #fca5a5;
}

.photo-actions {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: flex-end;
    gap: 4px;
    width: 100%;
}

.row-btn {
    padding: 4px 8px;
    margin: 0;
    border-radius: 5px;
    border: 1px solid rgba(148, 163, 184, 0.25);
    background: rgba(15, 23, 42, 0.8);
    color: #cbd5e1;
    font-size: 0.71rem;
    cursor: pointer;
}

.row-btn.active {
    border-color: rgba(45, 212, 191, 0.55);
    color: #5eead4;
}

.row-btn.locate:hover {
    border-color: rgba(56, 189, 248, 0.6);
    color: #7dd3fc;
}

.row-btn.remove:hover {
    border-color: rgba(239, 68, 68, 0.6);
    color: #fca5a5;
}

.removed-toggle {
    margin-left: auto;
}

.row-btn.align {
    border-color: rgba(45, 212, 191, 0.45);
    color: #99f6e4;
}

.row-btn.align:hover {
    background: rgba(13, 148, 136, 0.28);
    border-color: #2dd4bf;
    color: #ffffff;
}

.row-btn.solve:hover:not(:disabled) {
    border-color: rgba(251, 191, 36, 0.6);
    color: #fde68a;
}

.row-btn:disabled {
    opacity: 0.55;
    cursor: wait;
}

.solver-ready-count {
    font-size: 0.7rem;
    font-weight: 600;
    padding: 2px 7px;
    border-radius: 999px;
    white-space: nowrap;
    background: rgba(245, 158, 11, 0.15);
    border: 1px solid rgba(245, 158, 11, 0.45);
    color: #fcd34d;
}

.solver-ready-count.ok {
    background: rgba(16, 185, 129, 0.15);
    border-color: rgba(16, 185, 129, 0.45);
    color: #6ee7b7;
}

.solver-card {
    border: 1px solid rgba(148, 163, 184, 0.2);
    border-left: 3px solid rgba(245, 158, 11, 0.7);
    border-radius: 6px;
    background: rgba(15, 23, 42, 0.55);
    transition: border-color 0.15s ease;
}

.solver-card.ready {
    border-left-color: rgba(16, 185, 129, 0.8);
}

.solver-card:hover {
    border-color: rgba(148, 163, 184, 0.38);
}

.solver-card.ready:hover {
    border-left-color: rgba(16, 185, 129, 0.8);
}

.solver-card:not(.ready):hover {
    border-left-color: rgba(245, 158, 11, 0.7);
}

.solver-card-head {
    width: 100%;
    display: flex;
    align-items: center;
    gap: 7px;
    padding: 7px 9px;
    margin: 0;
    border: none;
    background: transparent;
    color: #e2e8f0;
    font-size: 0.8rem;
    text-align: left;
    cursor: pointer;
}

.solver-card-name {
    font-weight: 600;
}

.solver-tag {
    font-size: 0.64rem;
    color: #94a3b8;
    border: 1px solid rgba(148, 163, 184, 0.25);
    border-radius: 4px;
    padding: 0 5px;
}

.solver-pill {
    margin-left: auto;
    font-size: 0.68rem;
    font-weight: 600;
    padding: 2px 7px;
    border-radius: 999px;
    background: rgba(245, 158, 11, 0.14);
    border: 1px solid rgba(245, 158, 11, 0.42);
    color: #fcd34d;
    white-space: nowrap;
}

.solver-pill.ready {
    background: rgba(16, 185, 129, 0.16);
    border-color: rgba(16, 185, 129, 0.48);
    color: #6ee7b7;
}

.solver-chevron {
    color: #94a3b8;
    width: 10px;
}

.solver-card-body {
    padding: 2px 10px 10px;
    display: flex;
    flex-direction: column;
    gap: 8px;
}

.solver-card-body .uimg-hint {
    margin: 0;
}

.solver-field {
    display: flex;
    flex-direction: column;
    gap: 3px;
    overflow-wrap: anywhere;
}

.solver-card-actions {
    display: flex;
    justify-content: flex-end;
    gap: 6px;
}

.detected-note {
    font-weight: 400;
    color: #5eead4;
    margin-left: 4px;
}

.solver-dl-row {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px 12px;
    padding: 8px 10px;
    border: 1px solid rgba(148, 163, 184, 0.2);
    border-radius: 6px;
    background: rgba(2, 6, 23, 0.35);
}

.solver-dl-text {
    display: flex;
    flex-direction: column;
    gap: 2px;
    flex: 1 1 200px;
    min-width: 0;
    font-size: 0.75rem;
    color: #e2e8f0;
    overflow-wrap: anywhere;
}

.solver-dl-text .error-note {
    color: #fca5a5;
}

.solver-dl-progress {
    flex: 1 1 160px;
    height: 6px;
    border-radius: 999px;
    background: rgba(148, 163, 184, 0.2);
    overflow: hidden;
}

.solver-dl-progress-fill {
    height: 100%;
    background: #2dd4bf;
    transition: width 0.4s ease;
}

.solver-dl-progress-fill.indeterminate {
    animation: solver-dl-pulse 1.2s ease-in-out infinite;
}

@keyframes solver-dl-pulse {
    50% {
        opacity: 0.4;
    }
}

@media (prefers-reduced-motion: reduce) {
    .solver-dl-progress-fill {
        transition: none;
    }
    .solver-dl-progress-fill.indeterminate {
        animation: none;
    }
}

.batch-solve-bar {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    width: 100%;
}

.photo-edit-drawer {
    margin-top: 9px;
    padding-top: 9px;
    border-top: 1px solid rgba(148, 163, 184, 0.16);
    display: flex;
    flex-direction: column;
    gap: 8px;
}

.edit-top-helpers {
    display: flex;
    gap: 7px;
    align-items: center;
}

.target-lookup-wrap {
    position: relative;
    flex: 1;
}

.lookup-dropdown {
    position: absolute;
    top: calc(100% + 3px);
    left: 0;
    right: 0;
    z-index: 30;
    background: #090e1a;
    border: 1px solid rgba(45, 212, 191, 0.45);
    border-radius: 6px;
    max-height: 150px;
    overflow-y: auto;
    box-shadow: 0 10px 24px rgba(0, 0, 0, 0.75);
}

.lookup-option {
    width: 100%;
    padding: 6px 9px;
    margin: 0;
    border: none;
    border-bottom: 1px solid rgba(148, 163, 184, 0.12);
    background: transparent;
    color: #e2e8f0;
    font-size: 0.74rem;
    text-align: left;
    cursor: pointer;
}

.lookup-option:hover {
    background: rgba(45, 212, 191, 0.16);
}

.lookup-coords {
    color: #94a3b8;
    font-size: 0.69rem;
    margin-left: 4px;
}

.edit-grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 8px;
}

.col-span-2 {
    grid-column: span 2;
}

.parity-controls {
    display: flex;
    align-items: flex-end;
    justify-content: space-between;
    gap: 6px;
    padding-bottom: 2px;
}

.edit-footer {
    display: flex;
    align-items: center;
    gap: 7px;
}

@media (max-width: 400px) {
    .edit-grid {
        grid-template-columns: 1fr;
    }

    .col-span-2 {
        grid-column: span 1;
    }
}
</style>
