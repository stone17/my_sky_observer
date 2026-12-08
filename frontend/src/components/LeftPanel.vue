<script setup>
import { ref, onMounted, onUnmounted, watch, computed } from 'vue';
import { computeSensorFov, computeDefaultImageFov } from '../utils/fov.js';
import { getAstroNightDefaults } from '../utils/timeWindow.js';
import { pushErrorToast, describeHttpError } from '../utils/toast.js';
import {
    getObjectTypeLabel,
    getObjectTypeIcon,
    getObjectTypeDescription
} from '../utils/catalogMeta.js';
import {
    skyFrameMode,
    skyTargetPinned,
    showHorizon,
    showMeridian,
    showSolarSystem,
    showEphemeris,
    showCachedPhotos,
    showConstellations,
    showStarLabels,
    showDsos,
    applyTargetFilters,
    showGrid,
    openEphemerisModal,
    savedEphemerides,
    ensureEphemeridesLoaded,
    interpolateEphemerisAtTime,
    locateInSkyView,
    updateEphemerisItem
} from '../utils/skyViewOptions.js';
import {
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
    pickNativeUserImagesFolder,
    updateUserImageOverride,
    loadUserImagesFromBrowserFiles,
    openUserImagesModal,
    startInteractivePhotoAlignment
} from '../utils/userSkyImages.js';

const props = defineProps({
    settings: Object,
    clientSettings: Object,
    nightTimes: {
        type: Object,
        default: () => ({})
    },
    solarObjects: {
        type: Array,
        default: () => []
    },
    objects: {
        type: Array,
        default: () => []
    },
    availableTypes: Array,
    typeCounts: {
        type: Object,
        default: () => ({})
    },
    streamStatus: String,
    isDownloading: Boolean,
    downloadProgress: String,
    downloadDetails: {
        type: Object,
        default: null
    },
    systemFov: Number,
    selectedObject: Object,
    totalObjectsCount: {
        type: Number,
        default: 0
    },
    allCatalogCount: {
        type: Number,
        default: 0
    },
    filteredCount: {
        type: Number,
        default: 0
    },
    uncachedFilteredCount: {
        type: Number,
        default: 0
    },
    uncachedAllCount: {
        type: Number,
        default: 0
    },
    setupHash: {
        type: String,
        default: ''
    },
    activeTab: {
        type: String,
        default: 'filters'
    },
    showMobileList: {
        type: Boolean,
        default: false
    },
    effectiveObsTimeMs: {
        type: Number,
        default: 0
    }
});

const emit = defineEmits([
    'update-settings',
    'update-client-settings',
    'select-object',
    'start-stream',
    'stop-stream',
    'purge-cache',
    'download-filtered',
    'download-all',
    'stop-download',
    'dismiss-download-summary',
    'update-active-tab',
    'toggle-mobile-list'
]);

const activeTab = ref(props.activeTab); // 'filters' | 'equipment' | 'location' | 'sky' | 'images' | 'nina' | null

watch(() => props.activeTab, (newVal) => {
    activeTab.value = newVal;
    if (newVal === 'sky') {
        ensureEphemeridesLoaded();
        ensureUserImagesLoaded();
    }
});

const leftBrowserFolderInputRef = ref(null);

// Photos removed in the manager stay on disk but are hidden everywhere in the UI.
const listedSkyPhotos = computed(() => userSkyImages.value.filter((p) => !p.removed));

const activeFolderBasename = computed(() => {
    const raw = String(userImagesFolder.value || '').trim();
    if (!raw) return '';
    const parts = raw.split(/[\\/]/).filter(Boolean);
    return parts.length > 0 ? parts[parts.length - 1] : raw;
});

const handleQuickSelectUserFolder = async () => {
    const res = await pickNativeUserImagesFolder();
    if (!res.supported && leftBrowserFolderInputRef.value) {
        leftBrowserFolderInputRef.value.value = '';
        leftBrowserFolderInputRef.value.click();
    }
};

const handleLeftBrowserFolderChange = async (evt) => {
    const files = evt.target?.files;
    if (!files || files.length === 0) return;
    await loadUserImagesFromBrowserFiles(files, props.settings, props.objects);
};

const handleQuickLocateUserPhoto = (photo) => {
    if (!photo || !photo.mapped) return;
    if (!photo.visible) {
        updateUserImageOverride(photo, { visible: true });
    }
    showUserImages.value = true;
    const zoomFov = Math.max(1.2, Math.min(95.0, Math.max(photo.fov_w, photo.fov_h) * 2.8));
    locateInSkyView(photo.ra, photo.dec, photo.label || photo.filename, zoomFov);
};

const handleQuickAlignUserPhoto = (photo) => {
    if (!photo) return;
    const fallbackRa = Number.isFinite(Number(props.selectedObject?.ra))
        ? Number(props.selectedObject.ra)
        : 83.822;
    const fallbackDec = Number.isFinite(Number(props.selectedObject?.dec))
        ? Number(props.selectedObject.dec)
        : -5.391;
    startInteractivePhotoAlignment(photo, {
        fallbackRa,
        fallbackDec,
        settings: props.settings
    });
};

const setSkyFrameMode = (mode) => {
    skyFrameMode.value = mode === 'horizon' ? 'horizon' : 'sky';
};

const handleQuickLocateEphemeris = (ephem) => {
    if (!ephem) return;
    if (ephem.visible === false) {
        updateEphemerisItem(ephem.id, { visible: true });
    }
    showEphemeris.value = true;
    const tMs = Number.isFinite(props.effectiveObsTimeMs) && props.effectiveObsTimeMs > 0
        ? props.effectiveObsTimeMs
        : Date.now();
    const pos = interpolateEphemerisAtTime(ephem, tMs);
    if (pos) {
        locateInSkyView(pos.ra, pos.dec, ephem.name, 25.0);
    }
};

const onOpenLeftTab = (e) => {
    if (e.detail) {
        if (activeTab.value !== e.detail) {
            activeTab.value = e.detail;
            emit('update-active-tab', e.detail);
        }
    }
};

const toggleTab = (tabName) => {
    const next = activeTab.value === tabName ? null : tabName;
    activeTab.value = next;
    emit('update-active-tab', next);
};

const closePanel = () => {
    activeTab.value = null;
    emit('update-active-tab', null);
};

const onToggleMobileTargets = () => {
    emit('toggle-mobile-list');
};

const localSettings = ref({});
const localClientSettings = ref({});
const profiles = ref({});
const presets = ref({ cameras: {} });
const cacheStatus = ref({ size_mb: 0, count: 0, setup_count: 0, setup_size_mb: 0 });
const selectedProfileName = ref(null);
const newProfileName = ref("");

// Data Fetching
const fetchProfiles = async () => {
    try {
        const res = await fetch('/api/profiles');
        if (res.ok) {
            profiles.value = await res.json();
            selectedProfileName.value = localSettings.value.active_profile || null;
        }
    } catch (e) { console.error(e); }
};

const fetchPresets = async () => {
    try {
        const res = await fetch('/api/presets');
        if (res.ok) presets.value = await res.json();
    } catch (e) { console.error(e); }
};

const fetchCacheStatus = async () => {
    try {
        const query = props.setupHash ? `?setup_hash=${encodeURIComponent(props.setupHash)}` : '';
        const res = await fetch(`/api/cache/status${query}`);
        if (res.ok) cacheStatus.value = await res.json();
    } catch (e) { console.error(e); }
};

watch(() => props.setupHash, () => {
    fetchCacheStatus();
});

watch(
    () => [props.isDownloading, props.downloadDetails?.succeeded],
    () => {
        fetchCacheStatus();
    }
);

const isWideFovDss2 = computed(() => {
    const fov = Number(props.systemFov) || 0;
    const src = localSettings.value?.image_server?.source || 'dss2r';
    return fov >= 5.0 && (src === 'dss2r' || src === 'dss2b' || src === 'dss2ir');
});

const downloadPercent = computed(() => {
    const total = Number(props.downloadDetails?.total || 0);
    const current = Number(props.downloadDetails?.current || 0);
    if (total <= 0) return 0;
    return Math.min(100, Math.max(0, Math.round((current / total) * 100)));
});

const switchSurveySource = (newSource) => {
    if (!localSettings.value.image_server) {
        localSettings.value.image_server = { resolution: 1024, timeout: 120, source: newSource };
    } else {
        localSettings.value.image_server.source = newSource;
    }
    emitSettings();
};

// Sync settings
watch(() => props.settings, (newVal) => {
    if (newVal) {
        localSettings.value = JSON.parse(JSON.stringify(newVal));
        if (localSettings.value.min_altitude === undefined) localSettings.value.min_altitude = 30.0;
        if (localSettings.value.nina_host === undefined) localSettings.value.nina_host = "";
        if (localSettings.value.image_padding === undefined) localSettings.value.image_padding = 1.15;
        if (!localSettings.value.image_server || typeof localSettings.value.image_server !== 'object') {
            localSettings.value.image_server = { resolution: 1024, timeout: 120, source: 'dss2r' };
        } else {
            localSettings.value.image_server = {
                resolution: Number(localSettings.value.image_server.resolution) || 1024,
                timeout: Number(localSettings.value.image_server.timeout) || 120,
                source: localSettings.value.image_server.source || 'dss2r'
            };
        }
        selectedProfileName.value = localSettings.value.active_profile || null;
    }
}, { immediate: true, deep: true });

watch(() => props.clientSettings, (newVal) => {
    if (newVal) {
        localClientSettings.value = JSON.parse(JSON.stringify(newVal));
        if (localClientSettings.value.filter_active_alt === undefined) localClientSettings.value.filter_active_alt = true;
        if (localClientSettings.value.filter_na_alt === undefined) localClientSettings.value.filter_na_alt = true;
        if (localClientSettings.value.filter_active_hours === undefined) localClientSettings.value.filter_active_hours = true;
        if (localClientSettings.value.filter_na_hours === undefined) localClientSettings.value.filter_na_hours = true;
        if (localClientSettings.value.min_hours_altitude === undefined) {
            localClientSettings.value.min_hours_altitude = localSettings.value.min_altitude ?? 30.0;
        }
        if (localClientSettings.value.filter_active_mag === undefined) localClientSettings.value.filter_active_mag = true;
        if (localClientSettings.value.filter_na_mag === undefined) localClientSettings.value.filter_na_mag = true;
        if (localClientSettings.value.filter_active_size === undefined) localClientSettings.value.filter_active_size = true;
        if (localClientSettings.value.filter_na_size === undefined) localClientSettings.value.filter_na_size = true;
        if (localClientSettings.value.filter_active_time_window === undefined) localClientSettings.value.filter_active_time_window = false;
        if (!localClientSettings.value.selected_types) localClientSettings.value.selected_types = [];
        if (!Array.isArray(localClientSettings.value.favorites)) localClientSettings.value.favorites = [];
        if (localClientSettings.value.filter_favorites_only === undefined) localClientSettings.value.filter_favorites_only = false;
        if (!Array.isArray(localClientSettings.value.solar_categories)) {
            localClientSettings.value.solar_categories = ['sun_moon', 'planets', 'minor'];
        }
        if (localClientSettings.value.solar_filter_alt === undefined) {
            localClientSettings.value.solar_filter_alt = false;
        }
        if (!['dso', 'solar', 'favorites'].includes(localClientSettings.value.target_view_mode)) {
            localClientSettings.value.target_view_mode = localClientSettings.value.filter_favorites_only
                ? 'favorites'
                : 'dso';
        }
    }
}, { immediate: true, deep: true });

const activeTargetViewMode = computed(() => {
    const m = localClientSettings.value?.target_view_mode;
    if (m === 'solar' || m === 'favorites' || m === 'dso') return m;
    return localClientSettings.value?.filter_favorites_only ? 'favorites' : 'dso';
});

const setTargetViewMode = (mode) => {
    if (!['dso', 'solar', 'favorites'].includes(mode)) return;
    localClientSettings.value.target_view_mode = mode;
    localClientSettings.value.filter_favorites_only = mode === 'favorites';
    emitClientSettings();
};

const SOLAR_CATEGORY_DEFS = [
    {
        id: 'sun_moon',
        label: 'Sun & Moon',
        icon: '☀️',
        description: 'Daytime Sun & topocentric Moon with live phase'
    },
    {
        id: 'planets',
        label: 'Planets & Pluto',
        icon: '🪐',
        description: 'Mercury, Venus, Mars, Jupiter, Saturn, Uranus, Neptune & Pluto'
    },
    {
        id: 'minor',
        label: 'Comets & Minor Bodies',
        icon: '☄️',
        description: 'Custom trajectories downloaded from NASA JPL Horizons'
    }
];

const solarCategoryCounts = computed(() => {
    const counts = { sun_moon: 0, planets: 0, minor: 0 };
    for (const obj of props.solarObjects || []) {
        const cat = obj?.solar_category || 'planets';
        if (counts[cat] !== undefined) counts[cat] += 1;
    }
    return counts;
});

const isSolarCategoryActive = (catId) => {
    const cats = localClientSettings.value?.solar_categories;
    if (!Array.isArray(cats)) return true;
    return cats.includes(catId);
};

const toggleSolarCategory = (catId) => {
    const current = Array.isArray(localClientSettings.value.solar_categories)
        ? [...localClientSettings.value.solar_categories]
        : ['sun_moon', 'planets', 'minor'];
    const idx = current.indexOf(catId);
    if (idx === -1) {
        current.push(catId);
    } else {
        current.splice(idx, 1);
    }
    localClientSettings.value.solar_categories = current;
    emitClientSettings();
};

const selectSavedEphemerisAsTarget = (ephem) => {
    if (!ephem) return;
    const match = (props.solarObjects || []).find(
        (s) => s.ephemeris_id === ephem.id || s.name === ephem.name
    );
    if (match) {
        emit('select-object', match);
    } else {
        handleQuickLocateEphemeris(ephem);
    }
};

const clearAllFavorites = () => {
    if (!localClientSettings.value.favorites?.length) return;
    if (!confirm(`Clear all ${localClientSettings.value.favorites.length} saved favorites?`)) return;
    localClientSettings.value.favorites = [];
    localClientSettings.value.filter_favorites_only = false;
    if (localClientSettings.value.target_view_mode === 'favorites') {
        localClientSettings.value.target_view_mode = 'dso';
    }
    emitClientSettings();
};

onMounted(() => {
    fetchProfiles();
    fetchPresets();
    fetchCacheStatus();
    ensureEphemeridesLoaded();
    ensureUserImagesLoaded();
    // Collapse by default on narrow screens
    if (window.innerWidth <= 1024) {
        activeTab.value = null;
    }
    const interval = setInterval(fetchCacheStatus, 10000);
    window.addEventListener('open-left-tab', onOpenLeftTab);
    onUnmounted(() => {
        clearInterval(interval);
        window.removeEventListener('open-left-tab', onOpenLeftTab);
    });
});

const emitSettings = () => {
    emit('update-settings', localSettings.value);
};

const emitClientSettings = () => {
    emit('update-client-settings', localClientSettings.value);
};

// Object Type Helpers

const isAllTypesSelected = computed(() => {
    const sel = localClientSettings.value.selected_types || [];
    if (sel.length === 0) return true;
    if (sel.includes('__NONE__')) return false;
    const allTypes = props.availableTypes || [];
    return allTypes.length > 0 && allTypes.every(t => sel.includes(t));
});

const isTypeActive = (type) => {
    const sel = localClientSettings.value.selected_types || [];
    if (sel.length === 0) return true;
    if (sel.includes('__NONE__')) return false;
    return sel.includes(type);
};

const selectAllTypes = () => {
    localClientSettings.value.selected_types = [];
    emitClientSettings();
};

const clearSelectedTypes = () => {
    localClientSettings.value.selected_types = ['__NONE__'];
    emitClientSettings();
};

const toggleType = (type) => {
    const allTypes = props.availableTypes || [];
    const current = localClientSettings.value.selected_types || [];

    if (current.length === 0 || isAllTypesSelected.value) {
        // Currently "All" are active -> clicking one unchecks it (selects all except this one)
        const remaining = allTypes.filter(t => t !== type);
        localClientSettings.value.selected_types = remaining.length > 0 ? remaining : ['__NONE__'];
    } else if (current.includes('__NONE__')) {
        // Currently "None" are active -> clicking one selects just that type
        localClientSettings.value.selected_types = [type];
    } else {
        let next = current.filter(t => allTypes.includes(t));
        const idx = next.indexOf(type);
        if (idx === -1) {
            next.push(type);
        } else {
            next.splice(idx, 1);
        }
        if (next.length === 0) {
            localClientSettings.value.selected_types = ['__NONE__'];
        } else if (allTypes.length > 0 && allTypes.every(t => next.includes(t))) {
            localClientSettings.value.selected_types = [];
        } else {
            localClientSettings.value.selected_types = next;
        }
    }
    emitClientSettings();
};

const sortedAvailableTypes = computed(() => {
    if (!props.availableTypes) return [];
    return [...props.availableTypes].sort((a, b) => {
        const countDiff = (props.typeCounts?.[b] || 0) - (props.typeCounts?.[a] || 0);
        if (countDiff !== 0) return countDiff;
        return getObjectTypeLabel(a).localeCompare(getObjectTypeLabel(b));
    });
});

// Profile Actions
const extractEquipmentProfileData = (src) => {
    const out = {};
    if (src?.telescope) out.telescope = JSON.parse(JSON.stringify(src.telescope));
    if (src?.camera) out.camera = JSON.parse(JSON.stringify(src.camera));
    if (src?.image_padding !== undefined) out.image_padding = src.image_padding;
    return out;
};

const loadProfile = (name) => {
    if (profiles.value[name]) {
        const profileData = extractEquipmentProfileData(profiles.value[name]);

        localSettings.value = {
            ...localSettings.value,
            ...profileData,
            active_profile: name
        };

        selectedProfileName.value = name;
        emitSettings();
    }
};

const updateCurrentProfile = async () => {
    if (!selectedProfileName.value) return;
    const name = selectedProfileName.value;

    const profileData = extractEquipmentProfileData(localSettings.value);

    try {
        const res = await fetch(`/api/profiles/${encodeURIComponent(name)}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(profileData)
        });
        if (!res.ok) throw new Error(`Saving profile "${name}" failed (HTTP ${res.status})`);
        await fetchProfiles();
        localSettings.value.profiles = JSON.parse(JSON.stringify(profiles.value));
        emitSettings();
    } catch (e) { console.error(e); }
};

const createProfile = async () => {
    if (!newProfileName.value.trim()) return;
    const name = newProfileName.value.trim();

    const profileData = extractEquipmentProfileData(localSettings.value);

    try {
        await fetch(`/api/profiles/${name}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(profileData)
        });
        await fetchProfiles();

        selectedProfileName.value = name;
        localSettings.value.active_profile = name;
        localSettings.value.profiles = JSON.parse(JSON.stringify(profiles.value));

        emitSettings();
        newProfileName.value = "";
    } catch (e) {
        console.error(e);
        pushErrorToast(e?.message || 'Could not save profile', 'Profiles');
    }
};

const deleteProfile = async () => {
    if (!selectedProfileName.value) return;
    if (!confirm(`Delete profile "${selectedProfileName.value}"?`)) return;
    try {
        const res = await fetch(`/api/profiles/${encodeURIComponent(selectedProfileName.value)}`, { method: 'DELETE' });
        if (!res.ok) throw new Error(`Deleting profile "${selectedProfileName.value}" failed (HTTP ${res.status})`);
        await fetchProfiles();

        if (selectedProfileName.value === localSettings.value.active_profile) {
            localSettings.value.active_profile = null;
        }

        localSettings.value.profiles = JSON.parse(JSON.stringify(profiles.value));
        emitSettings();
        selectedProfileName.value = null;
    } catch (e) {
        console.error(e);
        pushErrorToast(e?.message || 'Could not delete profile', 'Profiles');
    }
};

const applyPreset = (cameraName) => {
    const cam = presets.value.cameras[cameraName];
    if (cam && localSettings.value.camera) {
        localSettings.value.camera.sensor_width = cam.width;
        localSettings.value.camera.sensor_height = cam.height;
        emitSettings();
    }
};

const selectedCameraPreset = computed({
    get() {
        if (!localSettings.value.camera || !presets.value.cameras) return "";
        const w = localSettings.value.camera.sensor_width;
        const h = localSettings.value.camera.sensor_height;
        for (const [name, specs] of Object.entries(presets.value.cameras)) {
            if (Math.abs(specs.width - w) < 0.01 && Math.abs(specs.height - h) < 0.01) {
                return name;
            }
        }
        return "";
    },
    set(val) {
        applyPreset(val);
    }
});

const purgeCache = async () => {
    if (!confirm("Are you sure you want to purge the cache? This will delete all downloaded images.")) return;
    await fetch('/api/cache/purge', { method: 'POST' });
    await fetchCacheStatus();
    emit('purge-cache');
};

// City Search
const cityQuery = ref("");
const cityResults = ref([]);
const isSearchingCity = ref(false);

const searchCity = async () => {
    if (!cityQuery.value || cityQuery.value.length < 2) return;
    isSearchingCity.value = true;
    try {
        const res = await fetch(`/api/geocode?city=${encodeURIComponent(cityQuery.value)}`);
        if (res.ok) {
            cityResults.value = await res.json();
        } else {
            pushErrorToast(await describeHttpError(res, 'City search failed'), 'Location');
        }
    } catch (e) {
        console.error(e);
        pushErrorToast(`City search failed: ${e?.message || e}`, 'Location');
    }
    finally { isSearchingCity.value = false; }
};

const selectCity = (city) => {
    if (!localSettings.value.location) localSettings.value.location = {};
    localSettings.value.location.latitude = city.latitude;
    localSettings.value.location.longitude = city.longitude;
    localSettings.value.location.city_name = city.name;
    emitSettings();
    cityResults.value = [];
    cityQuery.value = "";
};

const fovDisplay = computed(() => {
    const tel = localSettings.value?.telescope;
    const cam = localSettings.value?.camera;
    const pad = localSettings.value?.image_padding;
    const sensor = computeSensorFov(tel, cam);
    if (sensor.w > 0 && sensor.h > 0) {
        const imgFov = computeDefaultImageFov(tel, cam, pad);
        return `Optics: ${sensor.w.toFixed(2)}° × ${sensor.h.toFixed(2)}° (View: ${imgFov.toFixed(2)}°)`;
    }
    if (props.systemFov) return `${props.systemFov.toFixed(2)}°`;
    return "-";
});

const locationDisplay = computed(() => {
    const loc = localSettings.value.location;
    if (!loc) return "Not set";
    if (loc.city_name) return loc.city_name;
    if (loc.latitude !== undefined && loc.longitude !== undefined) {
        return `${loc.latitude.toFixed(2)}°, ${loc.longitude.toFixed(2)}°`;
    }
    return "Not set";
});

// Empty time_window_start / time_window_end mean "auto": follow the selected night's
// astronomical twilight. Only explicit user edits store fixed clock times.
const timeWindowDefaults = computed(() => getAstroNightDefaults(props.nightTimes));
const isTimeWindowAuto = computed(
    () => !localClientSettings.value.time_window_start && !localClientSettings.value.time_window_end
);

const onToggleTimeWindow = () => {
    emitClientSettings();
};

const setTimeWindowBound = (key, value) => {
    localClientSettings.value[key] = String(value || '').trim();
    emitClientSettings();
};

const resetTimeWindowToAstroNight = () => {
    localClientSettings.value.time_window_start = '';
    localClientSettings.value.time_window_end = '';
    emitClientSettings();
};

const activeFiltersCount = computed(() => {
    let count = 0;
    if (localClientSettings.value.filter_active_alt) count++;
    if (localClientSettings.value.filter_active_hours && localClientSettings.value.min_hours > 0) count++;
    if (localClientSettings.value.filter_active_time_window) count++;
    if (localClientSettings.value.filter_active_mag) count++;
    if (localClientSettings.value.filter_active_size && localClientSettings.value.min_size > 0) count++;
    if (localClientSettings.value.selected_types?.length > 0) count++;
    return count;
});
</script>

<template>
    <aside class="left-panel-wrapper">
        <!-- Mobile backdrop when drawer is open -->
        <div class="mobile-backdrop" v-if="activeTab" @click="closePanel"></div>

        <!-- Narrow Activity Rail -->
        <nav class="activity-rail" aria-label="Main Configuration Rail">
            <div class="rail-top">
                <button
                    type="button"
                    class="rail-btn"
                    :class="{ active: activeTab === 'filters' }"
                    @click="toggleTab('filters')"
                    title="Filters & Catalogs"
                    aria-label="Filters & Catalogs"
                >
                    <span class="rail-icon">⚡</span>
                    <span class="rail-label">Filters</span>
                    <span v-if="activeFiltersCount > 0" class="rail-badge">{{ activeFiltersCount }}</span>
                </button>

                <button
                    type="button"
                    class="rail-btn"
                    :class="{ active: activeTab === 'equipment' }"
                    @click="toggleTab('equipment')"
                    title="Equipment & Profiles"
                    aria-label="Equipment & Profiles"
                >
                    <span class="rail-icon">🔭</span>
                    <span class="rail-label">Rig</span>
                </button>

                <button
                    type="button"
                    class="rail-btn"
                    :class="{ active: activeTab === 'location' }"
                    @click="toggleTab('location')"
                    title="Observer Location"
                    aria-label="Observer Location"
                >
                    <span class="rail-icon">📍</span>
                    <span class="rail-label">Site</span>
                </button>

                <button
                    type="button"
                    class="rail-btn"
                    :class="{ active: activeTab === 'sky' }"
                    @click="toggleTab('sky')"
                    title="Sky View Options & Layers"
                    aria-label="Sky View Options & Layers"
                >
                    <span class="rail-icon">🌌</span>
                    <span class="rail-label">Sky</span>
                </button>

                <button
                    type="button"
                    class="rail-btn"
                    :class="{ active: activeTab === 'images' }"
                    @click="toggleTab('images')"
                    title="Image Server, Downloads & Cache"
                    aria-label="Image Server, Downloads & Cache"
                >
                    <span class="rail-icon">🖼️</span>
                    <span class="rail-label">Images</span>
                    <span v-if="isDownloading" class="rail-badge pulse">↓</span>
                </button>

                <button
                    type="button"
                    class="rail-btn"
                    :class="{ active: activeTab === 'nina' }"
                    @click="toggleTab('nina')"
                    title="N.I.N.A. Connection"
                    aria-label="N.I.N.A. Connection"
                >
                    <span class="rail-icon">📡</span>
                    <span class="rail-label">NINA</span>
                </button>

                <button
                    type="button"
                    class="rail-btn mobile-targets-rail-btn"
                    :class="{ active: showMobileList }"
                    @click="onToggleMobileTargets"
                    title="Targets & Altitude Graph"
                    aria-label="Targets & Altitude Graph"
                >
                    <span class="rail-icon">📋</span>
                    <span class="rail-label">Targets</span>
                    <span v-if="totalObjectsCount > 0" class="rail-badge">{{ totalObjectsCount > 999 ? '999+' : totalObjectsCount }}</span>
                </button>
            </div>

            <div class="rail-bottom">
                <div
                    class="status-dot"
                    :class="{
                        'online': streamStatus.includes('Complete') || streamStatus.includes('Loaded'),
                        'busy': isDownloading || streamStatus.includes('Connecting'),
                        'err': streamStatus.includes('Error')
                    }"
                    :title="`${streamStatus} (${totalObjectsCount} objects)`"
                ></div>
            </div>
        </nav>

        <!-- Expandable Drawer -->
        <div class="drawer-panel" v-if="activeTab">
            <header class="drawer-header">
                <h3>
                    <template v-if="activeTab === 'filters'">Target Filters</template>
                    <template v-else-if="activeTab === 'equipment'">Equipment & Profiles</template>
                    <template v-else-if="activeTab === 'location'">Observer Location</template>
                    <template v-else-if="activeTab === 'sky'">Sky View Options & Layers</template>
                    <template v-else-if="activeTab === 'images'">Images & Cache</template>
                    <template v-else-if="activeTab === 'nina'">N.I.N.A. Integration</template>
                </h3>
                <button type="button" class="drawer-close" @click="closePanel" title="Collapse Panel">✕</button>
            </header>

            <div class="drawer-body">
                <!-- TAB 1: FILTERS & CATALOGS -->
                <div v-if="activeTab === 'filters'" class="tab-section">
                    <!-- Central Target List Switcher (Deep Sky / Solar System / Favorites) -->
                    <div class="section-card target-mode-card">
                        <div class="section-title-row">
                            <h4>Target List</h4>
                        </div>
                        <div class="target-mode-stack" role="tablist" aria-label="Target List View">
                            <button
                                type="button"
                                role="tab"
                                class="target-mode-btn"
                                :class="{ active: activeTargetViewMode === 'dso' }"
                                :aria-selected="activeTargetViewMode === 'dso'"
                                @click="setTargetViewMode('dso')"
                                title="Browse Deep-Sky Catalog Targets (Galaxies, Nebulae, Clusters)"
                            >
                                <span class="tm-icon">✨</span>
                                <span class="tm-label">Deep Sky Targets</span>
                                <span class="tm-badge">{{ filteredCount }}</span>
                            </button>
                            <button
                                type="button"
                                role="tab"
                                class="target-mode-btn solar"
                                :class="{ active: activeTargetViewMode === 'solar' }"
                                :aria-selected="activeTargetViewMode === 'solar'"
                                @click="setTargetViewMode('solar')"
                                title="Browse Sun, Moon, Planets & JPL Ephemeris Objects"
                            >
                                <span class="tm-icon">🪐</span>
                                <span class="tm-label">Solar System Objects</span>
                                <span class="tm-badge">{{ solarObjects.length }}</span>
                            </button>
                            <button
                                type="button"
                                role="tab"
                                class="target-mode-btn favs"
                                :class="{ active: activeTargetViewMode === 'favorites' }"
                                :aria-selected="activeTargetViewMode === 'favorites'"
                                @click="setTargetViewMode('favorites')"
                                title="Browse Bookmarked Favorites across Deep Sky & Solar System"
                            >
                                <span class="tm-icon">{{ activeTargetViewMode === 'favorites' ? '★' : '☆' }}</span>
                                <span class="tm-label">Saved Favorites</span>
                                <span class="tm-badge">{{ (localClientSettings.favorites || []).length }}</span>
                            </button>
                        </div>
                    </div>

                    <!-- SOLAR SYSTEM VIEW CONTROLS -->
                    <template v-if="activeTargetViewMode === 'solar'">
                        <div class="section-card">
                            <div class="section-title-row">
                                <div class="title-with-sub">
                                    <h4>Solar System Categories</h4>
                                    <span class="sub-badge">{{ solarObjects.length }} live</span>
                                </div>
                            </div>

                            <div class="type-list-grid">
                                <button
                                    v-for="cat in SOLAR_CATEGORY_DEFS"
                                    :key="cat.id"
                                    type="button"
                                    class="type-chip"
                                    :class="{ active: isSolarCategoryActive(cat.id) }"
                                    @click="toggleSolarCategory(cat.id)"
                                    :title="cat.description"
                                >
                                    <span class="type-chip-icon">{{ cat.icon }}</span>
                                    <span class="type-chip-label">{{ cat.label }}</span>
                                    <span class="type-chip-count">{{ solarCategoryCounts[cat.id] || 0 }}</span>
                                </button>
                            </div>

                            <div v-if="savedEphemerides.length > 0" class="sky-ephem-mini-list">
                                <div
                                    v-for="ephem in savedEphemerides"
                                    :key="ephem.id"
                                    class="sky-ephem-mini-item"
                                    :class="{ muted: ephem.visible === false }"
                                >
                                    <span
                                        class="sky-ephem-dot"
                                        :style="{ backgroundColor: ephem.color || '#38bdf8' }"
                                    ></span>
                                    <span
                                        class="sky-ephem-name clickable"
                                        :title="`Select ${ephem.name}`"
                                        @click="selectSavedEphemerisAsTarget(ephem)"
                                    >
                                        {{ ephem.name }}
                                    </span>
                                    <button
                                        type="button"
                                        class="sky-ephem-mini-btn"
                                        @click="handleQuickLocateEphemeris(ephem)"
                                        title="Open Sky Map &amp; center on object at observing time"
                                    >
                                        ⌖
                                    </button>
                                </div>
                            </div>

                            <div class="sky-action-wrap">
                                <button
                                    type="button"
                                    class="btn-primary sky-ephem-manage-btn"
                                    @click="openEphemerisModal"
                                >
                                    <span>☄ + Add Solar Object (JPL Horizons)</span>
                                    <span v-if="savedEphemerides.length > 0" class="sky-ephem-count-badge">
                                        {{ savedEphemerides.length }}
                                    </span>
                                </button>
                            </div>
                        </div>

                        <div class="section-card">
                            <div class="section-title-row">
                                <h4>Solar Visibility Settings</h4>
                            </div>

                            <div class="threshold-item">
                                <div class="threshold-top">
                                    <label class="toggle-label">
                                        <input
                                            type="checkbox"
                                            v-model="localClientSettings.solar_filter_alt"
                                            @change="emitClientSettings"
                                        />
                                        <span>Filter by Min Peak Altitude (°)</span>
                                    </label>
                                    <input
                                        type="number"
                                        v-model.number="localSettings.min_altitude"
                                        :disabled="!localClientSettings.solar_filter_alt"
                                        @input="emitSettings"
                                        class="num-input"
                                    />
                                </div>
                            </div>

                            <div class="threshold-item">
                                <div class="threshold-sub-row" style="margin-top: 0;">
                                    <span class="sub-input-label" title="Lower altitude threshold (°) for counting visible hours">
                                        Visible Hours Altitude Limit (°)
                                    </span>
                                    <input
                                        type="number"
                                        step="1"
                                        min="0"
                                        max="90"
                                        v-model.number="localClientSettings.min_hours_altitude"
                                        @input="emitClientSettings"
                                        @change="emitClientSettings"
                                        class="num-input"
                                    />
                                </div>
                            </div>

                            <p class="helper-text" style="margin: 8px 0 0;">
                                Coordinates, phases, and angular sizes update live for the selected observing date &amp; time. Solar altitude uses local daytime.
                            </p>
                        </div>
                    </template>

                    <!-- FAVORITES & DEEP SKY VIEW CONTROLS -->
                    <template v-else>
                        <!-- Saved Favorites Summary Banner when in Favorites mode -->
                        <div v-if="activeTargetViewMode === 'favorites'" class="section-card">
                            <div class="section-title-row">
                                <h4>★ Saved Favorites ({{ (localClientSettings.favorites || []).length }})</h4>
                                <button
                                    v-if="(localClientSettings.favorites || []).length > 0"
                                    type="button"
                                    class="text-btn"
                                    @click="clearAllFavorites"
                                    title="Remove all saved targets from Favorites"
                                >
                                    Clear All
                                </button>
                            </div>
                            <p class="helper-text" style="margin: 0;">
                                Showing bookmarked targets across both Deep Sky catalogs and Solar System objects.
                            </p>
                        </div>

                        <!-- Target Thresholds -->
                        <div class="section-card">
                            <div class="section-title-row">
                                <h4>Visibility & Target Thresholds</h4>
                            </div>

                            <!-- Max Altitude -->
                        <div class="threshold-item">
                            <div class="threshold-top">
                                <label class="toggle-label">
                                    <input
                                        type="checkbox"
                                        v-model="localClientSettings.filter_active_alt"
                                        @change="emitClientSettings"
                                    />
                                    <span>Min Peak Altitude (°)</span>
                                </label>
                                <input
                                    type="number"
                                    v-model.number="localSettings.min_altitude"
                                    :disabled="!localClientSettings.filter_active_alt"
                                    @input="emitSettings"
                                    class="num-input"
                                />
                            </div>
                            <label class="na-toggle" v-if="localClientSettings.filter_active_alt">
                                <input
                                    type="checkbox"
                                    v-model="localClientSettings.filter_na_alt"
                                    @change="emitClientSettings"
                                />
                                <span>Include objects with unknown altitude</span>
                            </label>
                        </div>

                        <!-- Min Hours -->
                        <div class="threshold-item">
                            <div class="threshold-top">
                                <label class="toggle-label">
                                    <input
                                        type="checkbox"
                                        v-model="localClientSettings.filter_active_hours"
                                        @change="emitClientSettings"
                                    />
                                    <span>Min Visible Hours (h)</span>
                                </label>
                                <input
                                    type="number"
                                    step="0.5"
                                    min="0"
                                    v-model.number="localClientSettings.min_hours"
                                    :disabled="!localClientSettings.filter_active_hours"
                                    @input="emitClientSettings"
                                    @change="emitClientSettings"
                                    class="num-input"
                                />
                            </div>
                            <div class="threshold-sub-row">
                                <span class="sub-input-label" title="Lower altitude threshold (°) for what counts as visible time">
                                    Lower Altitude Limit (°)
                                </span>
                                <input
                                    type="number"
                                    step="1"
                                    min="0"
                                    max="90"
                                    v-model.number="localClientSettings.min_hours_altitude"
                                    @input="emitClientSettings"
                                    @change="emitClientSettings"
                                    class="num-input"
                                    title="Minimum altitude in degrees required for an object to count as visible"
                                />
                            </div>
                            <label class="na-toggle" v-if="localClientSettings.filter_active_hours">
                                <input
                                    type="checkbox"
                                    v-model="localClientSettings.filter_na_hours"
                                    @change="emitClientSettings"
                                />
                                <span>Include objects with unknown hours</span>
                            </label>
                        </div>

                        <!-- Hour Range (Time Window) -->
                        <div class="threshold-item">
                            <div class="threshold-top">
                                <label class="toggle-label" title="Restrict visible hours calculation to a custom time range (defaults to Astronomical Night)">
                                    <input
                                        type="checkbox"
                                        v-model="localClientSettings.filter_active_time_window"
                                        @change="onToggleTimeWindow"
                                    />
                                    <span>Hour Range (Time Window)</span>
                                </label>
                                <button
                                    type="button"
                                    class="text-btn"
                                    @click="resetTimeWindowToAstroNight"
                                    :class="{ active: isTimeWindowAuto }"
                                    :aria-pressed="isTimeWindowAuto"
                                    title="Follow astronomical night automatically for every observing date"
                                >
                                    {{ isTimeWindowAuto ? 'Auto: Astro Night' : 'Astro Night' }}
                                </button>
                            </div>
                            <div class="time-window-row">
                                <input
                                    type="time"
                                    :value="localClientSettings.time_window_start || timeWindowDefaults.start"
                                    :disabled="!localClientSettings.filter_active_time_window"
                                    @change="setTimeWindowBound('time_window_start', $event.target.value)"
                                    class="time-input"
                                    aria-label="Start time"
                                    title="Window start time (local)"
                                />
                                <span class="time-window-sep">to</span>
                                <input
                                    type="time"
                                    :value="localClientSettings.time_window_end || timeWindowDefaults.end"
                                    :disabled="!localClientSettings.filter_active_time_window"
                                    @change="setTimeWindowBound('time_window_end', $event.target.value)"
                                    class="time-input"
                                    aria-label="End time"
                                    title="Window end time (local)"
                                />
                            </div>
                        </div>

                        <!-- Max Magnitude -->
                        <div class="threshold-item">
                            <div class="threshold-top">
                                <label class="toggle-label">
                                    <input
                                        type="checkbox"
                                        v-model="localClientSettings.filter_active_mag"
                                        @change="emitClientSettings"
                                    />
                                    <span>Max Magnitude (≤)</span>
                                </label>
                                <input
                                    type="number"
                                    step="0.5"
                                    v-model.number="localClientSettings.max_magnitude"
                                    :disabled="!localClientSettings.filter_active_mag"
                                    @input="emitClientSettings"
                                    @change="emitClientSettings"
                                    class="num-input"
                                />
                            </div>
                            <label class="na-toggle" v-if="localClientSettings.filter_active_mag">
                                <input
                                    type="checkbox"
                                    v-model="localClientSettings.filter_na_mag"
                                    @change="emitClientSettings"
                                />
                                <span>Include unrated magnitude (N/A)</span>
                            </label>
                        </div>

                        <!-- Min Size -->
                        <div class="threshold-item">
                            <div class="threshold-top">
                                <label class="toggle-label">
                                    <input
                                        type="checkbox"
                                        v-model="localClientSettings.filter_active_size"
                                        @change="emitClientSettings"
                                    />
                                    <span>Min Size (arcmin ≥)</span>
                                </label>
                                <input
                                    type="number"
                                    step="1"
                                    min="0"
                                    v-model.number="localClientSettings.min_size"
                                    :disabled="!localClientSettings.filter_active_size"
                                    @input="emitClientSettings"
                                    @change="emitClientSettings"
                                    class="num-input"
                                />
                            </div>
                            <label class="na-toggle" v-if="localClientSettings.filter_active_size">
                                <input
                                    type="checkbox"
                                    v-model="localClientSettings.filter_na_size"
                                    @change="emitClientSettings"
                                />
                                <span>Include unknown size (N/A)</span>
                            </label>
                        </div>
                    </div>

                    <!-- Object Types -->
                    <div class="section-card">
                        <div class="section-title-row">
                            <div class="title-with-sub">
                                <h4>Object Types</h4>
                                <span class="sub-badge">
                                    {{ isAllTypesSelected ? 'All' : (localClientSettings.selected_types?.includes('__NONE__') ? '0' : localClientSettings.selected_types?.length) }}
                                    / {{ sortedAvailableTypes.length }}
                                </span>
                            </div>
                            <div class="inline-actions">
                                <button type="button" class="text-btn" @click="selectAllTypes">All</button>
                                <button type="button" class="text-btn" @click="clearSelectedTypes">None</button>
                            </div>
                        </div>
                        <div v-if="sortedAvailableTypes.length > 0" class="type-list-grid">
                            <button
                                v-for="type in sortedAvailableTypes"
                                :key="type"
                                type="button"
                                class="type-chip"
                                :class="{ active: isTypeActive(type) }"
                                @click="toggleType(type)"
                                :title="`${getObjectTypeLabel(type)} (${type}) — ${getObjectTypeDescription(type)}`"
                            >
                                <span class="type-chip-icon">{{ getObjectTypeIcon(type) }}</span>
                                <span class="type-chip-label">{{ getObjectTypeLabel(type) }}</span>
                                <span class="type-chip-count">{{ typeCounts[type] || 0 }}</span>
                            </button>
                        </div>
                        <div v-else class="empty-hint">No object types loaded yet.</div>
                    </div>
                    </template>
                </div>

                <!-- TAB 2: EQUIPMENT & PROFILES -->
                <div v-else-if="activeTab === 'equipment'" class="tab-section">
                    <div class="section-card">
                        <div class="section-title-row">
                            <h4>Equipment Profile</h4>
                            <span class="badge-accent">{{ selectedProfileName || 'Custom' }}</span>
                        </div>

                        <div class="profile-list" v-if="Object.keys(profiles).length > 0">
                            <button
                                v-for="(p, name) in profiles"
                                :key="name"
                                type="button"
                                class="profile-item"
                                :class="{ active: selectedProfileName === name }"
                                @click="loadProfile(name)"
                            >
                                <span>{{ name }}</span>
                                <span v-if="selectedProfileName === name" class="check">✓</span>
                            </button>
                        </div>

                        <div class="field-row" style="margin-top: 10px;">
                            <input
                                type="text"
                                v-model="newProfileName"
                                placeholder="New profile name..."
                                @keyup.enter="createProfile"
                                class="text-input"
                            />
                            <button type="button" class="btn-primary sm" @click="createProfile">Save New</button>
                        </div>

                        <div v-if="selectedProfileName" class="btn-row" style="margin-top: 8px;">
                            <button type="button" class="btn-secondary sm flex-1" @click="updateCurrentProfile">
                                Update "{{ selectedProfileName }}"
                            </button>
                            <button type="button" class="btn-danger sm" @click="deleteProfile" title="Delete Profile">
                                🗑️
                            </button>
                        </div>
                    </div>

                    <div class="section-card">
                        <h4>Optics & Sensor</h4>
                        <div class="form-field" v-if="localSettings.telescope">
                            <label>Telescope Focal Length (mm)</label>
                            <input
                                type="number"
                                v-model.number="localSettings.telescope.focal_length"
                                @change="emitSettings"
                                class="text-input"
                            />
                        </div>

                        <div class="form-field">
                            <label>Camera Preset</label>
                            <select v-model="selectedCameraPreset" class="select-input">
                                <option value="" disabled>Custom / Select Preset...</option>
                                <option v-for="(specs, name) in presets.cameras" :key="name" :value="name">
                                    {{ name }} ({{ specs.width }}×{{ specs.height }}mm)
                                </option>
                            </select>
                        </div>

                        <div class="two-col" v-if="localSettings.camera">
                            <div class="form-field">
                                <label>Sensor Width (mm)</label>
                                <input
                                    type="number"
                                    step="0.1"
                                    v-model.number="localSettings.camera.sensor_width"
                                    @change="emitSettings"
                                    class="text-input"
                                />
                            </div>
                            <div class="form-field">
                                <label>Sensor Height (mm)</label>
                                <input
                                    type="number"
                                    step="0.1"
                                    v-model.number="localSettings.camera.sensor_height"
                                    @change="emitSettings"
                                    class="text-input"
                                />
                            </div>
                        </div>

                        <div class="form-field">
                            <label>Framing Padding (1.0 = Exact Sensor FOV)</label>
                            <input
                                type="number"
                                step="0.05"
                                min="0.5"
                                max="3.0"
                                v-model.number="localSettings.image_padding"
                                @change="emitSettings"
                                class="text-input"
                            />
                        </div>

                        <div class="info-banner">
                            <span>Calculated System FOV:</span>
                            <strong>{{ fovDisplay }}</strong>
                        </div>
                    </div>
                </div>

                <!-- TAB 3: LOCATION -->
                <div v-else-if="activeTab === 'location'" class="tab-section">
                    <div class="section-card">
                        <div class="section-title-row">
                            <h4>Current Site</h4>
                            <span class="badge-accent">{{ locationDisplay }}</span>
                        </div>

                        <div class="form-field">
                            <label>Search City / Observatory</label>
                            <div class="field-row">
                                <input
                                    type="text"
                                    v-model="cityQuery"
                                    @keyup.enter="searchCity"
                                    placeholder="Enter city name..."
                                    class="text-input"
                                />
                                <button type="button" class="btn-primary sm" @click="searchCity">
                                    {{ isSearchingCity ? '...' : 'Search' }}
                                </button>
                            </div>
                        </div>

                        <ul v-if="cityResults.length > 0" class="search-results-list">
                            <li v-for="(city, idx) in cityResults" :key="idx" @click="selectCity(city)">
                                <strong>{{ city.name }}</strong>, {{ city.country }}
                                <small>({{ city.latitude.toFixed(2) }}, {{ city.longitude.toFixed(2) }})</small>
                            </li>
                        </ul>

                        <div class="two-col" v-if="localSettings.location" style="margin-top: 12px;">
                            <div class="form-field">
                                <label>Latitude (°)</label>
                                <input
                                    type="number"
                                    step="0.0001"
                                    v-model.number="localSettings.location.latitude"
                                    @change="emitSettings"
                                    class="text-input"
                                />
                            </div>
                            <div class="form-field">
                                <label>Longitude (°)</label>
                                <input
                                    type="number"
                                    step="0.0001"
                                    v-model.number="localSettings.location.longitude"
                                    @change="emitSettings"
                                    class="text-input"
                                />
                            </div>
                        </div>
                    </div>
                </div>

                <!-- TAB: SKY VIEW OPTIONS & LAYERS -->
                <div v-else-if="activeTab === 'sky'" class="tab-section">
                    <!-- Solar System & Ephemerides -->
                    <div class="section-card">
                        <div class="section-title-row">
                            <h4>☀️ Solar System &amp; Objects</h4>
                        </div>
                        <div class="threshold-item">
                            <label class="toggle-label">
                                <input type="checkbox" v-model="showSolarSystem" />
                                <span>Sun, Moon &amp; Planets</span>
                            </label>
                        </div>
                        <div class="threshold-item">
                            <label class="toggle-label">
                                <input type="checkbox" v-model="showEphemeris" />
                                <span>Ephemeris Trajectories</span>
                            </label>
                        </div>

                        <div v-if="savedEphemerides.length > 0" class="sky-ephem-mini-list">
                            <div
                                v-for="ephem in savedEphemerides"
                                :key="ephem.id"
                                class="sky-ephem-mini-item"
                                :class="{ muted: ephem.visible === false || !showEphemeris }"
                            >
                                <span
                                    class="sky-ephem-dot"
                                    :style="{ backgroundColor: ephem.color || '#38bdf8' }"
                                ></span>
                                <span class="sky-ephem-name" :title="ephem.name">{{ ephem.name }}</span>
                                <button
                                    type="button"
                                    class="sky-ephem-mini-btn"
                                    @click="handleQuickLocateEphemeris(ephem)"
                                    title="Open Sky Map &amp; center on object at observing time"
                                >
                                    ⌖
                                </button>
                                <button
                                    type="button"
                                    class="sky-ephem-mini-btn"
                                    @click="updateEphemerisItem(ephem.id, { visible: ephem.visible === false })"
                                    :title="ephem.visible === false ? 'Show trajectory' : 'Hide trajectory'"
                                >
                                    {{ ephem.visible === false ? '🚫' : '👁' }}
                                </button>
                            </div>
                        </div>

                        <div class="sky-action-wrap">
                            <button
                                type="button"
                                class="btn-primary sky-ephem-manage-btn"
                                @click="openEphemerisModal"
                            >
                                <span>☄ Manage / Download Ephemerides</span>
                                <span v-if="savedEphemerides.length > 0" class="sky-ephem-count-badge">
                                    {{ savedEphemerides.length }}
                                </span>
                            </button>
                        </div>
                    </div>

                    <!-- Grids & Reference Lines -->
                    <div class="section-card">
                        <div class="section-title-row">
                            <h4>🌐 Grids &amp; Reference Lines</h4>
                        </div>
                        <div class="threshold-item">
                            <label class="toggle-label">
                                <input type="checkbox" v-model="showGrid" />
                                <span>Celestial RA/Dec Grid</span>
                            </label>
                        </div>
                        <div class="threshold-item" v-if="settings.location">
                            <label class="toggle-label">
                                <input type="checkbox" v-model="showMeridian" />
                                <span>Local Meridian Line</span>
                            </label>
                        </div>
                        <div class="threshold-item">
                            <label class="toggle-label">
                                <input type="checkbox" v-model="showConstellations" />
                                <span>Constellation Lines &amp; Labels</span>
                            </label>
                        </div>
                        <div class="threshold-item">
                            <label class="toggle-label">
                                <input type="checkbox" v-model="showStarLabels" />
                                <span>Star Labels</span>
                            </label>
                        </div>
                    </div>

                    <!-- Deep Sky Objects & Catalogs -->
                    <div class="section-card">
                        <div class="section-title-row">
                            <h4>✨ Deep-Sky Objects &amp; Survey</h4>
                        </div>
                        <div class="threshold-item">
                            <label class="toggle-label">
                                <input type="checkbox" v-model="showDsos" />
                                <span>Deep-Sky Object Markers</span>
                            </label>
                        </div>
                        <div class="threshold-item" :class="{ 'sky-subtoggle-disabled': !showDsos }">
                            <label class="toggle-label">
                                <input
                                    type="checkbox"
                                    v-model="applyTargetFilters"
                                    :disabled="!showDsos"
                                />
                                <span>Apply Target List Filters to DSOs</span>
                            </label>
                        </div>
                        <div class="threshold-item">
                            <label class="toggle-label">
                                <input type="checkbox" v-model="showCachedPhotos" />
                                <span>Pre-composited Sky Survey Map</span>
                            </label>
                        </div>
                    </div>

                    <!-- User's Own Sky Photos Layer -->
                    <div class="section-card">
                        <div class="section-title-row">
                            <h4>📷 My Sky Photos</h4>
                            <span v-if="mappedUserSkyImages.length > 0" class="badge-accent">
                                {{ mappedUserSkyImages.length }} mapped
                            </span>
                        </div>

                        <input
                            ref="leftBrowserFolderInputRef"
                            type="file"
                            webkitdirectory
                            directory
                            multiple
                            style="display: none"
                            @change="handleLeftBrowserFolderChange"
                        />

                        <div class="threshold-item">
                            <label class="toggle-label">
                                <input type="checkbox" v-model="showUserImages" />
                                <span>Show My Sky Photos</span>
                            </label>
                        </div>

                        <div class="threshold-item" :class="{ 'sky-subtoggle-disabled': !showUserImages }">
                            <label class="toggle-label">
                                <input
                                    type="checkbox"
                                    v-model="showUserImageBorders"
                                    :disabled="!showUserImages"
                                />
                                <span>Photo Frame Borders &amp; Labels</span>
                            </label>
                        </div>

                        <div class="user-photo-blend-block" :class="{ 'sky-subtoggle-disabled': !showUserImages }">
                            <div class="sky-frame-row">
                                <button
                                    type="button"
                                    class="preset-btn sky-frame-btn"
                                    :class="{ active: userImagesBlendMode === 'normal' }"
                                    :aria-pressed="userImagesBlendMode === 'normal'"
                                    :disabled="!showUserImages"
                                    @click="userImagesBlendMode = 'normal'"
                                    title="Opaque/alpha overlay directly on top of the sky survey"
                                >
                                    Normal
                                </button>
                                <button
                                    type="button"
                                    class="preset-btn sky-frame-btn"
                                    :class="{ active: userImagesBlendMode === 'screen' }"
                                    :aria-pressed="userImagesBlendMode === 'screen'"
                                    :disabled="!showUserImages"
                                    @click="userImagesBlendMode = 'screen'"
                                    title="Screen-blend photos smoothly into the dark night sky"
                                >
                                    Screen Blend
                                </button>
                            </div>

                            <div class="user-opacity-row">
                                <span class="sky-frame-label">Opacity: {{ Math.round(userImagesOpacity * 100) }}%</span>
                                <input
                                    type="range"
                                    min="0.1"
                                    max="1"
                                    step="0.05"
                                    v-model.number="userImagesOpacity"
                                    :disabled="!showUserImages"
                                    class="user-opacity-slider"
                                />
                            </div>
                        </div>

                        <div v-if="userImagesFolder" class="user-folder-pill" :title="userImagesFolder">
                            <span class="user-folder-name">📁 {{ activeFolderBasename }}</span>
                            <button
                                v-if="userImagesSourceMode === 'local'"
                                type="button"
                                class="sky-ephem-mini-btn"
                                :disabled="isLoadingUserImages"
                                @click="refreshUserImages(true)"
                                title="Rescan photo folder"
                            >
                                ↻
                            </button>
                        </div>

                        <div v-if="listedSkyPhotos.length > 0" class="sky-ephem-mini-list">
                            <div
                                v-for="photo in listedSkyPhotos.slice(0, 8)"
                                :key="photo.id"
                                class="sky-ephem-mini-item"
                                :class="{ muted: !photo.visible || !photo.mapped || !showUserImages }"
                            >
                                <span
                                    class="sky-ephem-dot"
                                    :style="{ backgroundColor: photo.mapped ? '#2dd4bf' : '#f87171' }"
                                ></span>
                                <span class="sky-ephem-name" :title="photo.filename">
                                    {{ photo.label || photo.filename }}
                                </span>
                                <button
                                    type="button"
                                    class="sky-ephem-mini-btn"
                                    @click="handleQuickAlignUserPhoto(photo)"
                                    title="Visually drag, rotate &amp; scale this photo on the Sky View"
                                >
                                    ✥
                                </button>
                                <button
                                    v-if="photo.mapped"
                                    type="button"
                                    class="sky-ephem-mini-btn"
                                    @click="handleQuickLocateUserPhoto(photo)"
                                    title="Center Sky View on this photo"
                                >
                                    ⌖
                                </button>
                                <button
                                    v-if="photo.mapped"
                                    type="button"
                                    class="sky-ephem-mini-btn"
                                    @click="updateUserImageOverride(photo, { visible: !photo.visible })"
                                    :title="photo.visible ? 'Hide photo' : 'Show photo'"
                                >
                                    {{ photo.visible ? '👁' : '🚫' }}
                                </button>
                            </div>
                        </div>

                        <div class="user-photo-btn-row">
                            <button
                                type="button"
                                class="btn-primary sky-ephem-manage-btn"
                                :disabled="isLoadingUserImages"
                                @click="handleQuickSelectUserFolder"
                            >
                                <span>📁 {{ isLoadingUserImages ? userImagesScanLabel : 'Select Folder…' }}</span>
                            </button>
                            <button
                                type="button"
                                class="btn-secondary user-manage-btn"
                                @click="openUserImagesModal"
                                title="Open photo alignment manager & folder options"
                            >
                                ⚙ Manage
                                <span v-if="listedSkyPhotos.length > 0" class="sky-ephem-count-badge">
                                    {{ listedSkyPhotos.length }}
                                </span>
                            </button>
                        </div>
                    </div>

                    <!-- Target Tracking, Horizon & Observation Mode -->
                    <div class="section-card">
                        <div class="section-title-row">
                            <h4>⛰ Observation &amp; Target Lock</h4>
                        </div>
                        <div class="threshold-item">
                            <label
                                class="toggle-label"
                                title="Keep Sky Map view and framing locked onto the active target while spinning time"
                            >
                                <input type="checkbox" v-model="skyTargetPinned" />
                                <span>Pin View to Active Target</span>
                            </label>
                        </div>
                        <template v-if="settings.location">
                            <div class="threshold-item">
                                <label class="toggle-label">
                                    <input type="checkbox" v-model="showHorizon" />
                                    <span>Local Horizon &amp; Min-Altitude Ring</span>
                                </label>
                            </div>
                            <div class="sky-frame-block">
                                <div class="sky-frame-label">Sky Reference Frame:</div>
                                <div class="sky-frame-row">
                                    <button
                                        type="button"
                                        class="preset-btn sky-frame-btn"
                                        :class="{ active: skyFrameMode !== 'horizon' }"
                                        @click="setSkyFrameMode('sky')"
                                    >
                                        ✦ Equatorial
                                    </button>
                                    <button
                                        type="button"
                                        class="preset-btn sky-frame-btn"
                                        :class="{ active: skyFrameMode === 'horizon' }"
                                        @click="setSkyFrameMode('horizon')"
                                    >
                                        🧭 Horizon Fixed
                                    </button>
                                </div>
                            </div>
                        </template>
                    </div>
                </div>

                <!-- TAB 4: IMAGE SERVER, DOWNLOADS & CACHE -->
                <div v-else-if="activeTab === 'images'" class="tab-section">
                    <div class="section-card">
                        <h4>Batch Image Downloads</h4>
                        <p class="helper-text">
                            Pre-fetch sky survey images for offline use or rapid browsing. Already cached images for the current equipment setup are automatically skipped.
                        </p>
                        <div v-if="!isDownloading" class="btn-col">
                            <div
                                v-if="downloadDetails?.last_summary"
                                class="dl-summary-banner"
                                :class="{
                                    'has-errors': Number(downloadDetails.failed) > 0 || Boolean(downloadDetails.last_error),
                                    'is-ok': !(Number(downloadDetails.failed) > 0 || Boolean(downloadDetails.last_error))
                                }"
                            >
                                <span class="dl-summary-text">{{ downloadDetails.last_summary }}</span>
                                <button
                                    type="button"
                                    class="dl-summary-close"
                                    title="Dismiss"
                                    @click="$emit('dismiss-download-summary')"
                                >
                                    ✕
                                </button>
                            </div>
                            <button
                                type="button"
                                class="btn-primary"
                                :disabled="uncachedFilteredCount === 0"
                                @click="$emit('download-filtered')"
                                :title="
                                    uncachedFilteredCount > 0
                                        ? `Download ${uncachedFilteredCount} remaining filtered targets (${filteredCount - uncachedFilteredCount} of ${filteredCount} already cached)`
                                        : filteredCount > 0
                                          ? `All ${filteredCount} filtered targets are already cached for this setup`
                                          : 'No filtered targets to download'
                                "
                            >
                                <template v-if="filteredCount > 0 && uncachedFilteredCount === 0">
                                    ✓ All Filtered Cached ({{ filteredCount }})
                                </template>
                                <template v-else>
                                    ⬇️ Download Filtered ({{ uncachedFilteredCount }}<template v-if="filteredCount > uncachedFilteredCount"> of {{ filteredCount }}</template>)
                                </template>
                            </button>
                            <button
                                type="button"
                                class="btn-secondary"
                                :disabled="uncachedAllCount === 0"
                                @click="$emit('download-all')"
                                :title="
                                    uncachedAllCount > 0
                                        ? `Download ${uncachedAllCount} remaining catalog targets (${allCatalogCount - uncachedAllCount} of ${allCatalogCount} already cached)`
                                        : allCatalogCount > 0
                                          ? `All ${allCatalogCount} catalog targets are already cached for this setup`
                                          : 'No catalog targets to download'
                                "
                            >
                                <template v-if="allCatalogCount > 0 && uncachedAllCount === 0">
                                    ✓ Entire Catalog Cached ({{ allCatalogCount }})
                                </template>
                                <template v-else>
                                    ⬇️ Download Entire Catalog ({{ uncachedAllCount }}<template v-if="allCatalogCount > uncachedAllCount"> of {{ allCatalogCount }}</template>)
                                </template>
                            </button>
                        </div>
                        <div v-else class="download-active-box">
                            <div class="dl-header-row">
                                <span class="dl-status">
                                    <template v-if="downloadDetails?.total > 0">
                                        Downloading {{ downloadDetails.current }} of {{ downloadDetails.total }}
                                    </template>
                                    <template v-else>
                                        {{ downloadProgress || 'Starting download...' }}
                                    </template>
                                </span>
                                <span v-if="downloadDetails?.image_fov" class="dl-fov-pill">
                                    {{ Number(downloadDetails.image_fov).toFixed(2) }}° · {{ downloadDetails.image_source || 'dss2r' }}
                                </span>
                            </div>

                            <div class="dl-progress-track">
                                <div
                                    class="dl-progress-fill"
                                    :class="{ indeterminate: !downloadDetails?.total || downloadDetails.current === 0 }"
                                    :style="downloadDetails?.total > 0 && downloadDetails.current > 0 ? { width: `${downloadPercent}%` } : {}"
                                ></div>
                            </div>

                            <div v-if="downloadDetails?.active_targets?.length" class="dl-active-targets">
                                <div
                                    v-for="t in downloadDetails.active_targets"
                                    :key="t.name"
                                    class="dl-target-item"
                                >
                                    <div class="dl-target-top">
                                        <span class="dl-target-name">⟳ {{ t.name }}</span>
                                        <span class="dl-target-elapsed">{{ Math.max(0, Math.round(t.elapsed_s || 0)) }}s</span>
                                    </div>
                                    <div v-if="t.detail" class="dl-target-detail">
                                        {{ t.detail }}
                                    </div>
                                </div>
                            </div>
                            <div v-else class="dl-waiting-note">
                                Preparing target queue…
                            </div>

                            <div v-if="downloadDetails?.total > 0" class="dl-stats-row">
                                <span class="dl-stat-ok">✓ {{ downloadDetails.succeeded || 0 }} saved</span>
                                <span v-if="downloadDetails.already_cached > 0" class="dl-stat-muted">
                                    {{ downloadDetails.already_cached }} pre-cached
                                </span>
                                <span v-if="downloadDetails.failed > 0" class="dl-stat-err">
                                    ✗ {{ downloadDetails.failed }} failed
                                </span>
                            </div>

                            <div v-if="downloadDetails?.last_error" class="dl-inline-error" :title="downloadDetails.last_error">
                                <strong>{{ downloadDetails.last_error_target }}:</strong> {{ downloadDetails.last_error }}
                            </div>

                            <button type="button" class="btn-danger" @click="$emit('stop-download')">
                                🛑 Stop Downloading
                            </button>
                        </div>
                    </div>

                    <div class="section-card" v-if="localSettings.image_server">
                        <h4>Sky Survey Settings</h4>
                        <div class="form-field">
                            <label>Survey Source</label>
                            <select v-model="localSettings.image_server.source" @change="emitSettings" class="select-input">
                                <option value="dss2r">DSS2 Red — High Detail (Default)</option>
                                <option value="dss2b">DSS2 Blue — High Detail</option>
                                <option value="dss2ir">DSS2 IR — High Detail</option>
                                <option value="dss">DSS1 Optical — Faster Wide-Field (5°–20°)</option>
                                <option value="mellinger-r">Mellinger Optical — Ultra-Wide (&gt;10°)</option>
                            </select>
                        </div>

                        <div v-if="isWideFovDss2" class="wide-fov-hint">
                            <div class="wide-fov-hint-text">
                                <strong>Wide FOV ({{ Number(systemFov).toFixed(2) }}°):</strong>
                                NASA SkyView stitches multiple DSS2 plates at this field size (~20–40s per target).
                            </div>
                            <div class="wide-fov-hint-actions">
                                <button
                                    type="button"
                                    class="preset-btn"
                                    @click="switchSurveySource(systemFov >= 14 ? 'mellinger-r' : 'dss')"
                                >
                                    ⚡ Use {{ systemFov >= 14 ? 'Mellinger Ultra-Wide' : 'DSS1 Wide-Field' }}
                                </button>
                            </div>
                        </div>

                        <div class="two-col">
                            <div class="form-field">
                                <label>Resolution</label>
                                <select v-model.number="localSettings.image_server.resolution" @change="emitSettings" class="select-input">
                                    <option :value="256">256 px</option>
                                    <option :value="512">512 px</option>
                                    <option :value="1024">1024 px</option>
                                    <option :value="2048">2048 px</option>
                                </select>
                            </div>
                            <div class="form-field">
                                <label>Timeout (sec)</label>
                                <input
                                    type="number"
                                    min="10"
                                    max="300"
                                    v-model.number="localSettings.image_server.timeout"
                                    @change="emitSettings"
                                    class="text-input"
                                />
                            </div>
                        </div>
                    </div>

                    <div class="section-card">
                        <div class="section-title-row">
                            <h4>Local Image Cache</h4>
                            <span class="badge-accent">{{ cacheStatus.size_mb }} MB</span>
                        </div>
                        <div class="info-banner" style="margin-bottom: 6px;" title="Images cached specifically for your current telescope, camera, padding, resolution, and survey source">
                            <span>Current Setup:</span>
                            <strong>{{ cacheStatus.setup_count ?? (allCatalogCount - uncachedAllCount) }} images</strong>
                        </div>
                        <div class="info-banner" style="margin-bottom: 10px;" title="Total images stored on disk across all equipment setups, resolutions, and custom framings">
                            <span>All Setups (Total):</span>
                            <strong>{{ cacheStatus.count }} images</strong>
                        </div>
                        <button type="button" class="btn-danger full-width" @click="purgeCache">
                            🗑️ Purge Image Cache
                        </button>
                    </div>
                </div>

                <!-- TAB 5: N.I.N.A. -->
                <div v-else-if="activeTab === 'nina'" class="tab-section">
                    <div class="section-card">
                        <h4>N.I.N.A. Framing Assistant</h4>
                        <div class="form-field">
                            <label>Host / IP Address</label>
                            <input
                                type="text"
                                v-model="localSettings.nina_host"
                                placeholder="localhost or 192.168.x.x"
                                @change="emitSettings"
                                class="text-input"
                            />
                        </div>
                        <p class="helper-text">
                            Use <code>host.docker.internal</code> if running inside Docker, or the LAN IP address of your imaging PC.<br /><br />
                            <strong>Note:</strong> Requires the <em>Advanced API</em> plugin enabled in N.I.N.A.
                        </p>
                    </div>
                </div>
            </div>

            <footer class="drawer-footer">
                <span class="footer-status">{{ streamStatus }}</span>
                <span class="footer-count">{{ totalObjectsCount }} targets</span>
            </footer>
        </div>
    </aside>
</template>

<style scoped>
.left-panel-wrapper {
    display: flex;
    height: 100%;
    z-index: 1500;
    flex-shrink: 0;
    position: relative;
}

/* Activity Rail */
.activity-rail {
    width: 56px;
    background: #0f172a;
    border-right: 1px solid #1e293b;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    align-items: center;
    padding: 8px 0;
    user-select: none;
    z-index: 1502;
}

.rail-top {
    display: flex;
    flex-direction: column;
    gap: 6px;
    width: 100%;
    align-items: center;
}

.rail-btn {
    position: relative;
    width: 46px;
    height: 48px;
    border-radius: 8px;
    background: transparent;
    border: 1px solid transparent;
    color: #94a3b8;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 2px;
    cursor: pointer;
    padding: 4px 2px;
    transition: all 0.15s ease;
}

.rail-btn:hover {
    background: #1e293b;
    color: #f8fafc;
}

.rail-btn.active {
    background: rgba(16, 185, 129, 0.15);
    border-color: rgba(16, 185, 129, 0.4);
    color: #10b981;
}

.rail-icon {
    font-size: 1.15rem;
    line-height: 1;
}

.rail-label {
    font-size: 0.62rem;
    font-weight: 600;
    letter-spacing: 0.02em;
    text-transform: uppercase;
}

.rail-badge {
    position: absolute;
    top: 3px;
    right: 3px;
    background: #10b981;
    color: #064e3b;
    font-size: 0.6rem;
    font-weight: 700;
    min-width: 14px;
    height: 14px;
    border-radius: 7px;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 0 3px;
}

.rail-badge.pulse {
    background: #f59e0b;
    color: #000;
    animation: pulse 1.2s infinite;
}

@keyframes pulse {
    0%, 100% { opacity: 1; }
    50% { opacity: 0.4; }
}

.rail-bottom {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 10px;
    padding-bottom: 4px;
}

.fov-pill {
    display: flex;
    flex-direction: column;
    align-items: center;
    background: #1e293b;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 3px 4px;
    width: 46px;
    text-align: center;
}

.fov-lbl {
    font-size: 0.55rem;
    color: #64748b;
    text-transform: uppercase;
    font-weight: 700;
}

.fov-val {
    font-size: 0.68rem;
    color: #e2e8f0;
    font-weight: 600;
}

.status-dot {
    width: 10px;
    height: 10px;
    border-radius: 50%;
    background: #64748b;
}

.status-dot.online {
    background: #10b981;
    box-shadow: 0 0 6px rgba(16, 185, 129, 0.6);
}

.status-dot.busy {
    background: #f59e0b;
    box-shadow: 0 0 6px rgba(245, 158, 11, 0.6);
}

.status-dot.err {
    background: #ef4444;
}

/* Expandable Drawer */
.drawer-panel {
    width: 300px;
    background: #111827;
    border-right: 1px solid #374151;
    display: flex;
    flex-direction: column;
    height: 100%;
    z-index: 1501;
    box-shadow: 4px 0 12px rgba(0, 0, 0, 0.25);
}

.drawer-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin: 0 !important;
    padding: 10px 14px;
    background: #1f2937;
    border-bottom: 1px solid #374151;
}

.drawer-header h3 {
    margin: 0;
    font-size: 0.95rem;
    font-weight: 600;
    color: #f3f4f6;
}

.drawer-close {
    background: transparent;
    border: none;
    color: #9ca3af;
    cursor: pointer;
    font-size: 1rem;
    padding: 2px 6px;
    border-radius: 4px;
}

.drawer-close:hover {
    background: #374151;
    color: #fff;
}

.drawer-body {
    flex: 1;
    overflow-y: auto;
    padding: 12px;
}

.tab-section {
    display: flex;
    flex-direction: column;
    gap: 12px;
}

.section-card {
    background: #1f2937;
    border: 1px solid #374151;
    border-radius: 6px;
    padding: 10px 12px;
    box-shadow: 0 2px 6px rgba(0, 0, 0, 0.2);
    transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.section-card:hover {
    border-color: #4b5563;
    box-shadow: 0 4px 12px rgba(0, 0, 0, 0.35);
}

.user-photo-blend-block {
    display: flex;
    flex-direction: column;
    gap: 7px;
    margin: 8px 0;
}

.user-opacity-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
}

.user-opacity-slider {
    width: 110px;
    margin: 0;
}

.user-folder-pill {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    padding: 4px 8px;
    margin: 4px 0 6px;
    border-radius: 5px;
    background: rgba(13, 148, 136, 0.14);
    border: 1px solid rgba(45, 212, 191, 0.32);
    font-size: 0.73rem;
    color: #99f6e4;
}

.user-folder-name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

.user-photo-btn-row {
    display: flex;
    gap: 6px;
    margin-top: 8px;
}

.user-photo-btn-row .btn-primary {
    flex: 1;
}

.user-manage-btn {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 6px 10px;
    white-space: nowrap;
}

.section-card h4 {
    margin: 0 0 8px 0;
    font-size: 0.8rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: #9ca3af;
}

.section-title-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    margin-bottom: 8px;
}

.section-title-row h4 {
    margin: 0;
    white-space: nowrap;
}

/* Threshold items */
.threshold-item {
    padding: 6px 0;
    border-bottom: 1px solid rgba(55, 65, 81, 0.6);
}

.threshold-item:last-child {
    border-bottom: none;
    padding-bottom: 0;
}

.threshold-top {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
}

.threshold-sub-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    margin: 5px 0 0 20px;
}

.sub-input-label {
    font-size: 0.74rem;
    color: #9ca3af;
}

.toggle-label {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 0.82rem;
    color: #e5e7eb;
    cursor: pointer;
    margin: 0;
}

.toggle-label input[type="checkbox"] {
    accent-color: #10b981;
    width: 14px;
    height: 14px;
    margin: 0;
}

.na-toggle {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 0.72rem;
    color: #9ca3af;
    margin: 4px 0 0 20px;
    cursor: pointer;
}

.na-toggle input[type="checkbox"] {
    accent-color: #f59e0b;
    width: 12px;
    height: 12px;
    margin: 0;
}

.num-input {
    width: 68px;
    background: #111827;
    border: 1px solid #4b5563;
    color: #fff;
    border-radius: 4px;
    padding: 3px 6px;
    font-size: 0.82rem;
    text-align: center;
    margin: 0;
    height: 28px;
}

.num-input:disabled {
    opacity: 0.4;
    cursor: not-allowed;
}

.time-window-row {
    display: flex;
    align-items: center;
    gap: 6px;
    margin: 6px 0 2px 20px;
}

.time-input {
    flex: 1;
    min-width: 0;
    background: #111827;
    border: 1px solid #4b5563;
    color: #fff;
    border-radius: 4px;
    padding: 3px 6px;
    font-size: 0.8rem;
    text-align: center;
    height: 28px;
    color-scheme: dark;
}

.time-input:disabled {
    opacity: 0.4;
    cursor: not-allowed;
}

.time-window-sep {
    font-size: 0.75rem;
    color: #9ca3af;
}

/* Object Types & Catalogs */
.title-with-sub {
    display: flex;
    align-items: center;
    gap: 6px;
    min-width: 0;
}

.sub-badge {
    font-size: 0.68rem;
    background: #111827;
    border: 1px solid #374151;
    color: #9ca3af;
    padding: 1px 6px;
    border-radius: 999px;
    font-weight: 600;
    white-space: nowrap;
    flex-shrink: 0;
    line-height: 1.3;
}

.type-list-grid {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 5px;
    width: 100%;
}

.type-chip {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    min-width: 0;
    box-sizing: border-box;
    background: #111827;
    border: 1px solid #374151;
    color: #9ca3af;
    padding: 6px 10px;
    border-radius: 6px;
    font-size: 0.78rem;
    cursor: pointer;
    text-align: left;
    margin: 0;
    transition: all 0.15s;
}

.type-chip:hover {
    border-color: #6b7280;
    color: #f3f4f6;
}

.type-chip.active {
    background: rgba(16, 185, 129, 0.14);
    border-color: rgba(16, 185, 129, 0.55);
    color: #ecfdf5;
}

.type-chip-icon {
    font-size: 0.88rem;
    line-height: 1;
    width: 18px;
    text-align: center;
    flex-shrink: 0;
}

.type-chip-label {
    flex: 1;
    font-weight: 600;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}

.type-chip.active .type-chip-label {
    color: #10b981;
}

.type-chip-count {
    font-size: 0.68rem;
    background: rgba(31, 41, 55, 0.9);
    color: #9ca3af;
    padding: 1px 6px;
    border-radius: 999px;
    font-weight: 600;
    flex-shrink: 0;
}

.type-chip.active .type-chip-count {
    background: rgba(16, 185, 129, 0.22);
    color: #34d399;
}

.catalog-grid {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 6px;
    width: 100%;
}

.cat-chip {
    display: flex;
    flex-direction: column;
    gap: 2px;
    width: 100%;
    min-width: 0;
    max-width: 100%;
    box-sizing: border-box;
    overflow: hidden;
    background: #111827;
    border: 1px solid #374151;
    color: #9ca3af;
    padding: 6px 10px;
    border-radius: 6px;
    cursor: pointer;
    text-align: left;
    user-select: none;
    transition: all 0.15s;
    margin: 0;
}

.cat-chip:hover {
    border-color: #6b7280;
    color: #e5e7eb;
}

.cat-chip.active {
    background: rgba(16, 185, 129, 0.14);
    border-color: rgba(16, 185, 129, 0.55);
    color: #ecfdf5;
}

.cat-chip-main {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 6px;
}

.cat-chip-title {
    font-size: 0.8rem;
    font-weight: 600;
    color: #e5e7eb;
}

.cat-chip.active .cat-chip-title {
    color: #10b981;
}

.cat-chip-code {
    font-size: 0.66rem;
    background: rgba(31, 41, 55, 0.9);
    color: #9ca3af;
    padding: 1px 6px;
    border-radius: 4px;
    font-weight: 700;
    text-transform: uppercase;
}

.cat-chip.active .cat-chip-code {
    background: rgba(16, 185, 129, 0.22);
    color: #34d399;
}

.cat-chip-sub {
    font-size: 0.68rem;
    color: #6b7280;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}

.cat-chip.active .cat-chip-sub {
    color: #9ca3af;
}

/* Forms & Inputs */
.form-field {
    margin-bottom: 10px;
}

.form-field:last-child {
    margin-bottom: 0;
}

.form-field label {
    display: block;
    font-size: 0.75rem;
    color: #9ca3af;
    margin-bottom: 4px;
}

.text-input,
.select-input {
    width: 100%;
    background: #111827;
    border: 1px solid #4b5563;
    color: #f3f4f6;
    border-radius: 4px;
    padding: 6px 8px;
    font-size: 0.82rem;
    margin: 0;
    height: 32px;
    box-sizing: border-box;
}

.two-col {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 8px;
}

.field-row {
    display: flex;
    gap: 6px;
    align-items: center;
}

.btn-row {
    display: flex;
    gap: 6px;
}

.btn-col {
    display: flex;
    flex-direction: column;
    gap: 8px;
}

.flex-1 {
    flex: 1;
}

.full-width {
    width: 100%;
}

.btn-primary,
.btn-secondary,
.btn-danger {
    border: none;
    border-radius: 4px;
    padding: 7px 10px;
    font-size: 0.8rem;
    font-weight: 600;
    cursor: pointer;
    margin: 0;
    transition: opacity 0.15s;
}

.btn-primary {
    background: #10b981;
    color: #064e3b;
}

.btn-secondary {
    background: #374151;
    color: #f3f4f6;
}

.btn-danger {
    background: #ef4444;
    color: #fff;
}

.btn-primary.sm,
.btn-secondary.sm,
.btn-danger.sm {
    padding: 5px 8px;
    font-size: 0.75rem;
    height: 32px;
    white-space: nowrap;
}

.text-btn {
    background: transparent;
    border: none;
    color: #60a5fa;
    font-size: 0.75rem;
    cursor: pointer;
    padding: 2px 4px;
    margin: 0;
}

.text-btn:hover {
    text-decoration: underline;
}

.text-btn.active {
    color: #34d399;
    font-weight: 600;
}

.inline-actions {
    display: flex;
    gap: 6px;
    flex-shrink: 0;
}

.badge-accent {
    background: rgba(16, 185, 129, 0.15);
    color: #10b981;
    font-size: 0.72rem;
    padding: 2px 6px;
    border-radius: 4px;
    font-weight: 600;
}

.profile-list {
    display: flex;
    flex-direction: column;
    gap: 4px;
    max-height: 150px;
    overflow-y: auto;
}

.profile-item {
    display: flex;
    justify-content: space-between;
    align-items: center;
    background: #111827;
    border: 1px solid #374151;
    color: #e5e7eb;
    padding: 6px 10px;
    border-radius: 4px;
    font-size: 0.8rem;
    cursor: pointer;
    text-align: left;
    margin: 0;
}

.profile-item:hover {
    border-color: #6b7280;
}

.profile-item.active {
    border-color: #10b981;
    background: rgba(16, 185, 129, 0.1);
}

.check {
    color: #10b981;
    font-weight: bold;
}

.info-banner {
    display: flex;
    justify-content: space-between;
    align-items: center;
    background: #111827;
    padding: 6px 10px;
    border-radius: 4px;
    font-size: 0.78rem;
    color: #9ca3af;
    margin-top: 8px;
}

.info-banner strong {
    color: #10b981;
}

.search-results-list {
    list-style: none;
    padding: 0;
    margin: 6px 0 0 0;
    max-height: 150px;
    overflow-y: auto;
    border: 1px solid #374151;
    border-radius: 4px;
    background: #111827;
}

.search-results-list li {
    padding: 6px 8px;
    font-size: 0.78rem;
    cursor: pointer;
    border-bottom: 1px solid #1f2937;
    display: flex;
    flex-direction: column;
}

.search-results-list li:hover {
    background: #374151;
}

.helper-text {
    font-size: 0.75rem;
    color: #9ca3af;
    line-height: 1.4;
    margin: 0 0 10px 0;
}

.download-active-box {
    display: flex;
    flex-direction: column;
    gap: 8px;
    background: #111827;
    padding: 10px;
    border-radius: 6px;
    border: 1px solid rgba(245, 158, 11, 0.65);
}

.dl-header-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 6px;
}

.dl-status {
    font-size: 0.8rem;
    color: #fbbf24;
    font-weight: 600;
}

.dl-fov-pill {
    font-size: 0.68rem;
    color: #93c5fd;
    background: rgba(30, 58, 138, 0.45);
    border: 1px solid rgba(59, 130, 246, 0.4);
    border-radius: 999px;
    padding: 1px 7px;
    white-space: nowrap;
}

.dl-progress-track {
    width: 100%;
    height: 5px;
    background: #1f2937;
    border-radius: 999px;
    overflow: hidden;
}

.dl-progress-fill {
    height: 100%;
    background: linear-gradient(90deg, #f59e0b, #fbbf24);
    border-radius: 999px;
    transition: width 0.3s ease;
}

.dl-progress-fill.indeterminate {
    width: 35%;
    animation: dl-slide 1.4s ease-in-out infinite;
}

@keyframes dl-slide {
    0% { transform: translateX(-100%); }
    100% { transform: translateX(300%); }
}

.dl-active-targets {
    display: flex;
    flex-direction: column;
    gap: 5px;
}

.dl-target-item {
    background: rgba(30, 41, 59, 0.75);
    border: 1px solid rgba(71, 85, 105, 0.5);
    border-radius: 4px;
    padding: 5px 7px;
}

.dl-target-top {
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 0.75rem;
    color: #e5e7eb;
    font-weight: 600;
}

.dl-target-elapsed {
    font-variant-numeric: tabular-nums;
    color: #fbbf24;
    font-size: 0.72rem;
}

.dl-target-detail {
    font-size: 0.68rem;
    color: #94a3b8;
    margin-top: 2px;
    line-height: 1.3;
}

.dl-waiting-note {
    font-size: 0.72rem;
    color: #94a3b8;
    text-align: center;
}

.dl-stats-row {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    font-size: 0.72rem;
    justify-content: space-between;
}

.dl-stat-ok {
    color: #34d399;
}

.dl-stat-muted {
    color: #94a3b8;
}

.dl-stat-err {
    color: #f87171;
    font-weight: 600;
}

.dl-inline-error {
    font-size: 0.7rem;
    color: #fca5a5;
    background: rgba(127, 29, 29, 0.35);
    border: 1px solid rgba(239, 68, 68, 0.4);
    border-radius: 4px;
    padding: 4px 6px;
    line-height: 1.3;
    word-break: break-word;
}

.dl-summary-banner {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 6px;
    padding: 6px 8px;
    border-radius: 5px;
    font-size: 0.73rem;
    line-height: 1.35;
}

.dl-summary-banner.is-ok {
    background: rgba(6, 78, 59, 0.35);
    border: 1px solid rgba(16, 185, 129, 0.45);
    color: #a7f3d0;
}

.dl-summary-banner.has-errors {
    background: rgba(127, 29, 29, 0.35);
    border: 1px solid rgba(239, 68, 68, 0.5);
    color: #fecaca;
}

.dl-summary-text {
    flex: 1;
    word-break: break-word;
}

.dl-summary-close {
    background: transparent;
    border: none;
    color: inherit;
    opacity: 0.75;
    cursor: pointer;
    padding: 0 2px;
    font-size: 0.75rem;
}

.dl-summary-close:hover {
    opacity: 1;
}

.wide-fov-hint {
    background: rgba(120, 53, 15, 0.28);
    border: 1px solid rgba(245, 158, 11, 0.45);
    border-radius: 5px;
    padding: 7px 8px;
    margin-bottom: 10px;
    display: flex;
    flex-direction: column;
    gap: 6px;
}

.wide-fov-hint-text {
    font-size: 0.72rem;
    color: #fde68a;
    line-height: 1.35;
}

.wide-fov-hint-actions {
    display: flex;
}

.empty-hint {
    font-size: 0.78rem;
    color: #6b7280;
    text-align: center;
    padding: 8px 0;
}

.drawer-footer {
    padding: 8px 12px;
    background: #0f172a;
    border-top: 1px solid #1e293b;
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 0.72rem;
    color: #94a3b8;
}

.mobile-backdrop {
    display: none;
}

.mobile-targets-rail-btn {
    display: none;
}

/* Sky View Tab Controls */
.sky-action-wrap {
    margin-top: 10px;
}

.sky-ephem-manage-btn {
    width: 100%;
    justify-content: center;
    gap: 8px;
    font-size: 0.8rem;
}

.sky-ephem-count-badge {
    background: rgba(15, 23, 42, 0.55);
    color: #e0f2fe;
    border: 1px solid rgba(186, 230, 253, 0.35);
    border-radius: 999px;
    padding: 1px 7px;
    font-size: 0.7rem;
    font-weight: 700;
}

.sky-ephem-mini-list {
    display: flex;
    flex-direction: column;
    gap: 4px;
    margin-top: 8px;
    padding-top: 6px;
    border-top: 1px solid rgba(51, 65, 85, 0.45);
}

.sky-ephem-mini-item {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 4px 6px;
    border-radius: 6px;
    background: rgba(15, 23, 42, 0.55);
    border: 1px solid rgba(51, 65, 85, 0.55);
    transition: opacity 0.15s ease;
}

.sky-ephem-mini-item.muted {
    opacity: 0.48;
}

.sky-ephem-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    flex-shrink: 0;
}

.sky-ephem-name {
    flex: 1;
    min-width: 0;
    font-size: 0.75rem;
    color: #e2e8f0;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}

.sky-ephem-name.clickable {
    cursor: pointer;
}

.sky-ephem-name.clickable:hover {
    color: #38bdf8;
    text-decoration: underline;
}

.target-mode-card {
    padding: 10px 12px;
}

.target-mode-stack {
    display: flex;
    flex-direction: column;
    gap: 5px;
    width: 100%;
}

.target-mode-btn {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    min-width: 0;
    box-sizing: border-box;
    padding: 7px 10px !important;
    border-radius: 6px;
    border: 1px solid #374151;
    background: #111827;
    color: #9ca3af;
    font-size: 0.78rem;
    font-weight: 600;
    text-align: left;
    cursor: pointer;
    margin: 0;
    transition: all 0.15s ease;
}

.target-mode-btn:hover {
    border-color: #6b7280;
    color: #f3f4f6;
}

.target-mode-btn.active {
    background: rgba(16, 185, 129, 0.16);
    border-color: rgba(16, 185, 129, 0.55);
    color: #ecfdf5;
    box-shadow: 0 2px 6px rgba(0, 0, 0, 0.28);
}

.target-mode-btn.solar.active {
    background: rgba(245, 158, 11, 0.16);
    border-color: rgba(245, 158, 11, 0.55);
    color: #fef3c7;
}

.target-mode-btn.favs.active {
    background: rgba(251, 191, 36, 0.16);
    border-color: rgba(251, 191, 36, 0.6);
    color: #fef9c3;
}

.tm-icon {
    font-size: 0.88rem;
    line-height: 1;
    width: 18px;
    text-align: center;
    flex-shrink: 0;
}

.tm-label {
    flex: 1;
    min-width: 0;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}

.tm-badge {
    font-size: 0.68rem;
    padding: 1px 6px;
    border-radius: 999px;
    background: rgba(15, 23, 42, 0.8);
    border: 1px solid rgba(71, 85, 105, 0.5);
    color: inherit;
    font-weight: 700;
    flex-shrink: 0;
}

.sky-ephem-mini-btn {
    background: rgba(30, 41, 59, 0.75);
    border: 1px solid rgba(71, 85, 105, 0.6);
    border-radius: 4px;
    color: #cbd5e1;
    font-size: 0.72rem;
    line-height: 1;
    padding: 3px 5px;
    cursor: pointer;
    transition: all 0.15s ease;
}

.sky-ephem-mini-btn:hover {
    background: rgba(56, 189, 248, 0.2);
    border-color: rgba(56, 189, 248, 0.55);
    color: #f8fafc;
}

.sky-subtoggle-disabled {
    opacity: 0.45;
}

.sky-frame-block {
    margin-top: 10px;
}

.sky-frame-label {
    font-size: 0.78rem;
    color: #94a3b8;
    margin-bottom: 6px;
}

.sky-frame-row {
    display: flex;
    gap: 6px;
}

/* Segmented toggle / preset buttons. Pico styles every <button> as a solid primary
   button, so the inactive and active states need explicit, distinct styles. */
.preset-btn {
    margin: 0;
    padding: 6px 10px;
    font-size: 0.76rem;
    line-height: 1.2;
    border-radius: 6px;
    border: 1px solid rgba(148, 163, 184, 0.35);
    background: rgba(30, 41, 59, 0.6);
    color: #cbd5e1;
    cursor: pointer;
    box-shadow: none;
    transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.preset-btn:hover:not(:disabled) {
    border-color: rgba(96, 165, 250, 0.6);
    color: #f1f5f9;
    background: rgba(51, 65, 85, 0.8);
}

.preset-btn:focus-visible {
    outline: 2px solid #60a5fa;
    outline-offset: 1px;
}

.preset-btn.active {
    background: rgba(37, 99, 235, 0.9);
    border-color: #3b82f6;
    color: #ffffff;
    font-weight: 600;
}

.preset-btn:disabled {
    opacity: 0.45;
    cursor: not-allowed;
}

.sky-frame-btn {
    flex: 1;
    padding: 6px 8px;
    font-size: 0.76rem;
}

@media (max-width: 1024px) {
    .mobile-targets-rail-btn {
        display: flex;
    }

    .drawer-panel {
        position: fixed;
        top: 0;
        left: 56px;
        bottom: 0;
        width: calc(100vw - 56px);
        max-width: 340px;
        z-index: 2500;
    }

    .mobile-backdrop {
        display: block;
        position: fixed;
        top: 0;
        left: 56px;
        right: 0;
        bottom: 0;
        background: rgba(0, 0, 0, 0.6);
        z-index: 2400;
    }
}

/* Phone layout: convert left rail into a bottom navigation bar */
@media (max-width: 768px) {
    .left-panel-wrapper {
        width: 0;
        height: 0;
    }

    .activity-rail {
        position: fixed;
        bottom: 0;
        left: 0;
        right: 0;
        top: auto;
        width: 100vw;
        height: calc(56px + env(safe-area-inset-bottom, 0px));
        padding: 4px 6px calc(4px + env(safe-area-inset-bottom, 0px)) 6px;
        box-sizing: border-box;
        flex-direction: row;
        justify-content: space-around;
        border-right: none;
        border-top: 1px solid #1e293b;
        z-index: 2800;
    }

    .rail-top {
        flex-direction: row;
        justify-content: space-around;
        align-items: center;
        width: 100%;
        gap: 2px;
    }

    .rail-btn {
        flex: 1;
        max-width: 68px;
        height: 46px;
        padding: 3px 2px;
    }

    .rail-icon {
        font-size: 1.05rem;
    }

    .rail-label {
        font-size: 0.58rem;
    }

    .rail-bottom {
        display: none;
    }

    .drawer-panel {
        top: 8vh;
        left: 0;
        right: 0;
        bottom: calc(56px + env(safe-area-inset-bottom, 0px));
        width: 100vw;
        max-width: 100vw;
        height: auto;
        border-right: none;
        border-top: 1px solid #374151;
        border-radius: 14px 14px 0 0;
        box-shadow: 0 -8px 24px rgba(0, 0, 0, 0.75);
        z-index: 2600;
    }

    .mobile-backdrop {
        top: 0;
        left: 0;
        right: 0;
        bottom: calc(56px + env(safe-area-inset-bottom, 0px));
        z-index: 2550;
    }
}
</style>
