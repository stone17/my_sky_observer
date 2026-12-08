<script setup>
import { ref, computed, watch, onUnmounted } from 'vue';
import {
    isUserImagesModalOpen,
    closeUserImagesModal,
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
import { useKeyLayerWhile } from '../utils/keyboardLayers.js';

const props = defineProps({
    settings: { type: Object, default: () => ({}) },
    objects: { type: Array, default: () => [] },
    selectedObject: { type: Object, default: null }
});

const folderInput = ref('');
const browserDirInputRef = ref(null);
const editingId = ref(null);
const targetSearchQuery = ref('');
const showSolverConfig = ref(false);
const showRemovedImages = ref(false);
const isBatchSolving = ref(false);
let cancelBatchSolveFlag = false;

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

watch(
    isUserImagesModalOpen,
    async (open) => {
        if (open) {
            ensureUserImagesLoaded();
            fetchSkyshotIndexStatus();
            fetchAstapDownloadStatus();
            folderInput.value =
                userImagesSourceMode.value === 'local' ? userImagesFolder.value : '';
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
        } else {
            editingId.value = null;
        }
    },
    { immediate: true }
);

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

// In-app downloads shown in Plate Solving Settings (ASTAP first: it is the default solver).
const solverDownloads = computed(() => {
    const rows = [];
    const astap = astapDownloadStatus.value;
    if (astap) {
        rows.push({
            key: 'astap',
            status: astap,
            title: `ASTAP (command-line solver + ${astap.database} star database)`,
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
        });
    }
    const skyshot = skyshotIndexStatus.value;
    if (skyshot) {
        rows.push({
            key: 'skyshot',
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
        });
    }
    return rows;
});

const handleClearAstrometryKey = async () => {
    await savePlateSolverSettings({ astrometry_api_key: '' });
    solverForm.value.astrometry_api_key = '';
};

const SOLVER_NOT_READY = {
    astap: [
        'Local ASTAP was not found. Use "Download ASTAP" in Plate Solving Settings below, or set the path to an existing ASTAP install.',
        'ASTAP Not Configured'
    ],
    skyshot: [
        'Skyshot needs its executable and its index. Use "Download Skyshot Index" in Plate Solving Settings below (and set the executable path if Skyshot was not detected).',
        'Skyshot Not Configured'
    ],
    astrometry_net: [
        'Enter your free nova.astrometry.net API key (or local ansvr URL) in Plate Solving Settings below.',
        'Astrometry.net Key Required'
    ]
};

const ensureSolverReady = (solverName) => {
    const ready = {
        astap: astapReady.value,
        skyshot: skyshotReady.value,
        astrometry_net: astrometryReady.value
    }[solverName];
    if (ready) return true;
    showSolverConfig.value = true;
    const [msg, title] = SOLVER_NOT_READY[solverName] || ['Solver is not configured.', 'Solver Not Ready'];
    pushErrorToast(msg, title);
    return false;
};

const handleSolveSingle = async (item, solverName) => {
    if (!ensureSolverReady(solverName)) return;
    await solveUserSkyImage(item, solverName);
};

const handleBatchSolve = async (solverName) => {
    if (isBatchSolving.value) {
        cancelBatchSolveFlag = true;
        return;
    }
    const targets = batchSolveTargets.value.slice();
    if (targets.length === 0) return;

    if (!ensureSolverReady(solverName)) return;

    isBatchSolving.value = true;
    cancelBatchSolveFlag = false;
    try {
        for (const item of targets) {
            if (cancelBatchSolveFlag) break;
            await solveUserSkyImage(item, solverName);
        }
    } finally {
        isBatchSolving.value = false;
        cancelBatchSolveFlag = false;
    }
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
    closeUserImagesModal();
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

const onKeyDown = (e) => {
    if (e.key === 'Escape') {
        e.preventDefault();
        closeUserImagesModal();
    }
};

// Topmost keyboard layer while open: Escape closes only this modal.
const releaseKeyLayer = useKeyLayerWhile(watch, () => isUserImagesModalOpen.value, onKeyDown);
onUnmounted(releaseKeyLayer);
</script>

<template>
    <transition name="uimg-modal">
        <div
            v-if="isUserImagesModalOpen"
            class="uimg-modal-backdrop"
            @click.self="closeUserImagesModal"
        >
            <div
                class="uimg-modal-card"
                role="dialog"
                aria-modal="true"
                aria-label="My Sky Photos Manager"
            >
                <div class="uimg-header">
                    <div class="uimg-title-wrap">
                        <span class="uimg-icon">📷</span>
                        <div>
                            <h3>My Sky Photos</h3>
                            <p class="uimg-subtitle">
                                Map a folder of your astrophotography images (WCS / AVM / FITS / ASTAP) onto the Sky View
                            </p>
                        </div>
                    </div>
                    <button
                        type="button"
                        class="uimg-close-btn"
                        @click="closeUserImagesModal"
                        title="Close (Esc)"
                    >
                        ✕
                    </button>
                </div>

                <div class="uimg-body">
                    <input
                        ref="browserDirInputRef"
                        type="file"
                        webkitdirectory
                        directory
                        multiple
                        class="hidden-file-input"
                        @change="handleBrowserFilesSelected"
                    />

                    <!-- Folder Selection Card -->
                    <div class="uimg-panel">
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
                                placeholder="Or paste local/server folder path (e.g. D:\Astro\Finished)..."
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
                            Automatically reads embedded <strong>AVM / XMP</strong> (PixInsight, AstroBin), <strong>FITS WCS</strong> headers, and <strong>.wcs / ASTAP .ini</strong> sidecars.
                        </div>
                    </div>

                    <!-- Layer Appearance Controls -->
                    <div class="uimg-panel layer-bar">
                        <label class="inline-check">
                            <input type="checkbox" v-model="showUserImages" />
                            <span>Show on Sky View</span>
                        </label>

                        <label class="inline-check">
                            <input type="checkbox" v-model="showUserImageBorders" />
                            <span>Frame Borders</span>
                        </label>

                        <div class="blend-group">
                            <span class="mini-lbl">Blend:</span>
                            <button
                                type="button"
                                class="mini-seg"
                                :class="{ active: userImagesBlendMode === 'normal' }"
                                @click="userImagesBlendMode = 'normal'"
                            >
                                Normal
                            </button>
                            <button
                                type="button"
                                class="mini-seg"
                                :class="{ active: userImagesBlendMode === 'screen' }"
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
                                class="opacity-slider"
                            />
                        </div>
                    </div>

                    <!-- Plate Solving Settings (Local ASTAP CLI & Online Astrometry.net API) -->
                    <div class="uimg-panel solver-config-panel">
                        <div class="solver-header-row" @click="showSolverConfig = !showSolverConfig">
                            <div class="solver-status-pills">
                                <span class="mini-lbl">Plate Solvers:</span>
                                <span class="solver-pill" :class="{ ready: astapReady }">
                                    ⚡ ASTAP: {{ astapReady ? 'Ready' : 'Not found' }}
                                </span>
                                <span class="solver-pill" :class="{ ready: skyshotReady }">
                                    🚀 Skyshot: {{ skyshotReady ? 'Ready' : 'Not set up' }}
                                </span>
                                <span class="solver-pill" :class="{ ready: astrometryReady }">
                                    🌐 Astrometry.net: {{ astrometryReady ? 'Ready' : 'No API key' }}
                                </span>
                            </div>
                            <button type="button" class="uimg-btn compact">
                                {{ showSolverConfig ? '▾ Hide Settings' : '⚙ Solver Settings' }}
                            </button>
                        </div>

                        <div v-if="showSolverConfig" class="solver-drawer">
                            <div class="edit-grid">
                                <div class="col-span-2">
                                    <label class="mini-lbl">
                                        Local ASTAP Executable / Folder Path
                                        <span v-if="plateSolverStatus.astap?.executable" class="detected-note">
                                            (Detected: {{ plateSolverStatus.astap.executable }})
                                        </span>
                                    </label>
                                    <input
                                        type="text"
                                        v-model="solverForm.astap_path"
                                        placeholder="Leave blank to auto-detect (e.g. C:\Program Files\ASTAP\astap_cli.exe)"
                                        class="uimg-input compact"
                                    />
                                </div>
                                <div>
                                    <label class="mini-lbl">
                                        Skyshot Executable / Folder Path
                                        <span v-if="plateSolverStatus.skyshot?.executable" class="detected-note">
                                            (Detected: {{ plateSolverStatus.skyshot.executable }})
                                        </span>
                                    </label>
                                    <input
                                        type="text"
                                        v-model="solverForm.skyshot_path"
                                        placeholder="Blank = PATH or ~/.cargo/bin/skyshot"
                                        class="uimg-input compact"
                                    />
                                </div>
                                <div>
                                    <label class="mini-lbl">
                                        Skyshot Index Folder
                                        <span v-if="plateSolverStatus.skyshot?.index_path" class="detected-note">
                                            (✓ Found)
                                        </span>
                                    </label>
                                    <input
                                        type="text"
                                        v-model="solverForm.skyshot_index_path"
                                        placeholder="e.g. ~/skyshot/data/skyshot-full-2026.10.17.2"
                                        class="uimg-input compact"
                                    />
                                </div>
                                <div>
                                    <label class="mini-lbl">
                                        Astrometry.net API Key
                                        <span v-if="plateSolverStatus.config?.has_astrometry_api_key" class="detected-note">
                                            (✓ Saved)
                                        </span>
                                    </label>
                                    <input
                                        type="password"
                                        v-model="solverForm.astrometry_api_key"
                                        :placeholder="
                                            plateSolverStatus.config?.has_astrometry_api_key
                                                ? '•••••••• (enter new key to replace)'
                                                : 'Paste free API key from nova.astrometry.net'
                                        "
                                        class="uimg-input compact"
                                    />
                                </div>
                                <div>
                                    <label class="mini-lbl">Astrometry.net Server URL</label>
                                    <input
                                        type="text"
                                        v-model="solverForm.astrometry_api_url"
                                        placeholder="https://nova.astrometry.net or http://127.0.0.1:8080"
                                        class="uimg-input compact"
                                    />
                                </div>
                            </div>
                            <div
                                v-for="dl in solverDownloads"
                                :key="dl.key"
                                class="solver-dl-row"
                            >
                                <template v-if="dl.status.state === 'running'">
                                    <div class="solver-dl-text">
                                        <strong>
                                            {{ dl.status.phase === 'installing' ? dl.installingText : dl.downloadingText }}
                                        </strong>
                                        <span v-if="dl.status.phase !== 'installing'" class="mini-lbl">
                                            {{ formatMB(dl.status.bytes_done) }} / {{ formatMB(dl.status.bytes_total) }}
                                            ({{ Math.floor(dl.status.percent) }}%)
                                        </span>
                                    </div>
                                    <div
                                        class="solver-dl-progress"
                                        role="progressbar"
                                        :aria-label="`${dl.title} download progress`"
                                        :aria-valuenow="Math.floor(dl.status.percent)"
                                        aria-valuemin="0"
                                        aria-valuemax="100"
                                    >
                                        <div
                                            class="solver-dl-progress-fill"
                                            :class="{ indeterminate: dl.status.phase === 'installing' }"
                                            :style="{ width: `${dl.status.phase === 'installing' ? 100 : dl.status.percent}%` }"
                                        ></div>
                                    </div>
                                    <button type="button" class="uimg-btn compact danger" @click="dl.cancel">
                                        Cancel
                                    </button>
                                </template>
                                <template v-else-if="dl.status.installed">
                                    <span class="solver-dl-text">
                                        <strong>{{ dl.installedText }}</strong>
                                        <span v-if="dl.installedDetail" class="mini-lbl">{{ dl.installedDetail }}</span>
                                    </span>
                                </template>
                                <template v-else>
                                    <div class="solver-dl-text">
                                        <strong>{{ dl.title }}</strong>
                                        <span v-if="dl.status.unavailable_reason" class="mini-lbl">
                                            {{ dl.status.unavailable_reason }}
                                        </span>
                                        <span v-else class="mini-lbl">{{ dl.description }}</span>
                                        <span
                                            v-if="dl.status.state === 'error' || dl.status.state === 'cancelled'"
                                            class="mini-lbl"
                                            :class="{ 'error-note': dl.status.state === 'error' }"
                                        >
                                            {{ dl.status.message }}
                                        </span>
                                    </div>
                                    <button
                                        type="button"
                                        class="uimg-btn primary compact"
                                        :disabled="!dl.status.can_download"
                                        @click="dl.start"
                                    >
                                        ⬇ {{ dl.buttonText }}<template v-if="dl.status.download_size_bytes"> ({{ formatMB(dl.status.download_size_bytes) }})</template>
                                    </button>
                                </template>
                            </div>
                            <div class="solver-save-row">
                                <span class="uimg-hint">
                                    <strong>Tip:</strong> ASTAP solves stacks/FITS in ~1–2s offline; Skyshot blind-solves offline in milliseconds with no hints (needs its ~840 MB index); Astrometry.net blind-solves heavily edited/cropped JPEGs; <strong>✥ Align</strong> lets you place any photo visually on the Sky Map.
                                </span>
                                <div class="solver-btn-group">
                                    <button
                                        v-if="plateSolverStatus.config?.has_astrometry_api_key"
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
                                        ✓ Save Solver Settings
                                    </button>
                                </div>
                            </div>
                        </div>
                    </div>

                    <!-- Discovered Images List -->
                    <div class="uimg-list-section">
                        <div class="list-header-row">
                            <span class="list-title">
                                Images in Folder ({{ mappedUserSkyImages.length }} shown / {{ activeUserImages.length }} total)
                            </span>
                            <label v-if="removedCount > 0" class="inline-check removed-toggle">
                                <input type="checkbox" v-model="showRemovedImages" />
                                <span>Show removed ({{ removedCount }})</span>
                            </label>
                            <div v-if="unmappedCount > 0" class="batch-solve-bar">
                                <button
                                    type="button"
                                    class="uimg-btn compact"
                                    @click="handleBatchSolve('astap')"
                                    :title="isBatchSolving ? 'Stop batch solving' : 'Solve unmapped/estimated images offline with local ASTAP'"
                                >
                                    {{ isBatchSolving ? '🛑 Stop Batch' : `⚡ Solve Unmapped via ASTAP (${unmappedCount})` }}
                                </button>
                                <button
                                    v-if="!isBatchSolving"
                                    type="button"
                                    class="uimg-btn compact"
                                    @click="handleBatchSolve('astrometry_net')"
                                    title="Blind-solve unmapped/estimated images online with Astrometry.net"
                                >
                                    🌐 Solve via Astrometry.net
                                </button>
                                <button
                                    v-if="!isBatchSolving"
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
                            No user photo folder loaded yet. Select a folder above to project your astrophotography onto the Sky Map.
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
                    </div>
                </div>
            </div>
        </div>
    </transition>
</template>

<style scoped>
.hidden-file-input {
    display: none;
}

.uimg-modal-backdrop {
    position: fixed;
    inset: 0;
    z-index: 2250;
    background: rgba(3, 6, 14, 0.8);
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 14px;
}

.uimg-modal-card {
    width: min(680px, 100%);
    max-height: 88vh;
    background: #0f172a;
    border: 1px solid rgba(45, 212, 191, 0.35);
    border-radius: 12px;
    box-shadow: 0 22px 54px rgba(0, 0, 0, 0.85);
    display: flex;
    flex-direction: column;
    overflow: hidden;
    color: #e2e8f0;
}

.uimg-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 13px 16px;
    background: rgba(15, 23, 42, 0.98);
    border-bottom: 1px solid rgba(148, 163, 184, 0.16);
}

.uimg-title-wrap {
    display: flex;
    align-items: center;
    gap: 10px;
}

.uimg-icon {
    font-size: 1.25rem;
}

.uimg-title-wrap h3 {
    margin: 0;
    font-size: 0.96rem;
    font-weight: 600;
    color: #f8fafc;
}

.uimg-subtitle {
    margin: 2px 0 0;
    font-size: 0.73rem;
    color: #94a3b8;
}

.uimg-close-btn {
    background: transparent;
    border: 1px solid transparent;
    color: #94a3b8;
    width: 28px;
    height: 28px;
    padding: 0;
    margin: 0;
    border-radius: 6px;
    cursor: pointer;
    font-size: 0.95rem;
}

.uimg-close-btn:hover {
    background: rgba(148, 163, 184, 0.15);
    color: #ffffff;
}

.uimg-body {
    padding: 14px 16px;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 12px;
}

.uimg-panel {
    background: rgba(30, 41, 59, 0.48);
    border: 1px solid rgba(148, 163, 184, 0.18);
    border-radius: 9px;
    padding: 10px 12px;
    display: flex;
    flex-direction: column;
    gap: 8px;
    box-shadow: 0 3px 10px rgba(0, 0, 0, 0.25);
    transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.uimg-panel:hover {
    border-color: rgba(148, 163, 184, 0.32);
    box-shadow: 0 5px 14px rgba(0, 0, 0, 0.38);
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
    flex-direction: row;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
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

.uimg-list-section {
    display: flex;
    flex-direction: column;
    gap: 8px;
}

.list-header-row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
}

.list-title {
    font-size: 0.76rem;
    font-weight: 600;
    color: #cbd5e1;
}

.unmapped-warn {
    font-size: 0.71rem;
    color: #fcd34d;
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
    background: rgba(30, 41, 59, 0.52);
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
    align-items: center;
    gap: 10px;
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
    max-width: 240px;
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
    align-items: center;
    gap: 4px;
    flex-shrink: 0;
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

.solver-header-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 8px;
    cursor: pointer;
}

.solver-status-pills {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 6px;
}

.solver-pill {
    font-size: 0.68rem;
    font-weight: 600;
    padding: 2px 7px;
    border-radius: 999px;
    background: rgba(15, 23, 42, 0.8);
    border: 1px solid rgba(148, 163, 184, 0.25);
    color: #94a3b8;
}

.solver-pill.ready {
    background: rgba(16, 185, 129, 0.16);
    border-color: rgba(16, 185, 129, 0.48);
    color: #6ee7b7;
}

.solver-drawer {
    margin-top: 4px;
    padding-top: 8px;
    border-top: 1px solid rgba(148, 163, 184, 0.16);
    display: flex;
    flex-direction: column;
    gap: 8px;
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
    margin-bottom: 8px;
    border: 1px solid rgba(148, 163, 184, 0.2);
    border-radius: 6px;
    background: rgba(2, 6, 23, 0.35);
}

.solver-dl-text {
    display: flex;
    flex-direction: column;
    gap: 2px;
    flex: 1 1 240px;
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

.solver-save-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 8px;
}

.solver-btn-group {
    display: flex;
    gap: 6px;
}

.batch-solve-bar {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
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

@media (max-width: 640px) {
    .photo-main-row {
        flex-wrap: wrap;
    }

    .photo-actions {
        width: 100%;
        justify-content: flex-end;
    }

    .edit-grid {
        grid-template-columns: 1fr;
    }

    .col-span-2 {
        grid-column: span 1;
    }
}
</style>
