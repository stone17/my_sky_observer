<script setup>
import { computed, ref } from 'vue';
import {
    resolveEffectiveTimeWindow,
    isTimestampInTimeWindow
} from '../utils/timeWindow.js';
import {
    DEG2RAD,
    RAD2DEG,
    wrapRaDeg,
    formatShortEveningBadge,
    resolveObservingEvening,
    resolveLiveTonightEveningKey,
    computeLstDeg,
    altitudeOfJ2000,
    computeSolarEquatorial,
    computeLunarAltitudeDeg,
    computeNightEphemerisForEvening,
    buildNightTimesFromEphemeris,
    doesGraphMatchEvening,
    doesNightTimesMatchEvening,
    resolveSessionRangeForEvening,
    shiftEvening
} from '../utils/observingTime.js';

const props = defineProps([
    'object',
    'location',
    'nightTimes',
    'settings',
    'clientSettings',
    'customCoords',
    'isLiveTime',
    'liveNowMs',
    'effectiveTimeMs',
    'observingEvening'
]);

const observerCoords = computed(() => {
    const loc = props.location || props.settings?.location;
    if (!loc) return null;
    const lat = Number(loc.latitude);
    const lon = Number(loc.longitude);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
    return {
        lat: Math.max(-89.999, Math.min(89.999, lat)),
        lon
    };
});

const effectiveNowRefMs = computed(() => {
    const n = Number(props.liveNowMs);
    return Number.isFinite(n) && n > 0 ? n : Date.now();
});

const effectiveLiveFlag = computed(() => props.isLiveTime !== false);

const activeTimeMs = computed(() => {
    if (effectiveLiveFlag.value) return effectiveNowRefMs.value;
    const t = Number(props.effectiveTimeMs);
    return Number.isFinite(t) && t > 0 ? t : effectiveNowRefMs.value;
});

const activeEvening = computed(() => {
    if (props.observingEvening && props.observingEvening.key) {
        return props.observingEvening;
    }
    return resolveObservingEvening(
        effectiveLiveFlag.value,
        effectiveNowRefMs.value,
        activeTimeMs.value
    );
});

const isDateOffset = computed(() => {
    return activeEvening.value.key !== resolveLiveTonightEveningKey(effectiveNowRefMs.value);
});

const eveningBadgeText = computed(() => {
    if (!isDateOffset.value) return '';
    return formatShortEveningBadge(activeEvening.value, effectiveNowRefMs.value);
});

const isSolarDaytimeChart = computed(() => Boolean(props.object?.solar_id === 'sun'));

const backendGraphMatchesEvening = computed(() => {
    if (props.object?.is_solar_system && Array.isArray(props.object.altitude_graph) && props.object.altitude_graph.length > 1) {
        return true;
    }
    return doesGraphMatchEvening(props.object?.altitude_graph, activeEvening.value?.key);
});

const backendNightTimesMatchesEvening = computed(() => {
    return doesNightTimesMatchEvening(props.nightTimes, activeEvening.value?.key);
});

const activeNightEphemeris = computed(() => {
    if (!observerCoords.value || !activeEvening.value) return null;
    return computeNightEphemerisForEvening(
        activeEvening.value.year,
        activeEvening.value.month0,
        activeEvening.value.day,
        observerCoords.value.lat,
        observerCoords.value.lon
    );
});

const effectiveNightTimes = computed(() => {
    if (backendNightTimesMatchesEvening.value) {
        return props.nightTimes;
    }
    if (activeNightEphemeris.value) {
        return buildNightTimesFromEphemeris(activeNightEphemeris.value);
    }
    return props.nightTimes;
});

// Session timeline: uses exact Astropy backend curve when matching active evening,
// or synthesizes a 0ms 50-point ephemeris curve immediately when scrubbing dates.
const baseGraphTimeline = computed(() => {
    if (!props.object) return [];
    const src = props.object.altitude_graph;

    if (backendGraphMatchesEvening.value && Array.isArray(src) && src.length > 0) {
        return src.map((pt) => ({
            time: pt.time,
            ms: new Date(pt.time).getTime(),
            altitude: pt.altitude
        }));
    }

    if (observerCoords.value && activeEvening.value) {
        const range = resolveSessionRangeForEvening({
            evening: activeEvening.value,
            observerLocation: observerCoords.value,
            object: null,
            nightTimes: backendNightTimesMatchesEvening.value ? props.nightTimes : null
        });
        const startMs = range.startMs;
        const endMs = range.endMs;
        if (Number.isFinite(startMs) && Number.isFinite(endMs) && endMs > startMs) {
            const { lat, lon } = observerCoords.value;
            const raDeg = wrapRaDeg(parseFloat(props.object.ra) || 0);
            const decDeg = Math.max(-89.999, Math.min(89.999, parseFloat(props.object.dec) || 0));

            const steps = 50;
            const out = new Array(steps);
            for (let i = 0; i < steps; i++) {
                const ms = startMs + (i / (steps - 1)) * (endMs - startMs);
                // Catalog RA/Dec are J2000: use the precession-corrected zenith.
                const alt = altitudeOfJ2000(raDeg, decDeg, ms, lat, lon);
                out[i] = {
                    time: new Date(ms).toISOString(),
                    ms,
                    altitude: alt
                };
            }
            return out;
        }
    }

    if (Array.isArray(src) && src.length > 0) {
        return src.map((pt) => ({
            time: pt.time,
            ms: new Date(pt.time).getTime(),
            altitude: pt.altitude
        }));
    }
    return [];
});

const hasCustomFovCoords = computed(() => {
    const c = props.customCoords;
    if (!c || !observerCoords.value || baseGraphTimeline.value.length === 0) return false;
    return Number.isFinite(Number(c.ra)) && Number.isFinite(Number(c.dec));
});

const customCoordTooltip = computed(() => {
    if (!hasCustomFovCoords.value) return '';
    const ra = wrapRaDeg(Number(props.customCoords.ra));
    const dec = Number(props.customCoords.dec);
    const totalMin = Math.round((ra / 15.0) * 60);
    const hh = Math.floor(totalMin / 60) % 24;
    const mm = totalMin % 60;
    const sign = dec >= 0 ? '+' : '−';
    return `Live Sensor FOV: RA ${String(hh).padStart(2, '0')}h ${String(mm).padStart(2, '0')}m, Dec ${sign}${Math.abs(dec).toFixed(1)}°`;
});

const effectiveAltitudeGraph = computed(() => {
    const timeline = baseGraphTimeline.value;
    if (timeline.length === 0) return [];
    if (!hasCustomFovCoords.value) {
        return timeline;
    }

    const { lat, lon } = observerCoords.value;
    const raDeg = wrapRaDeg(Number(props.customCoords.ra));
    const decRad = Math.max(-89.999, Math.min(89.999, Number(props.customCoords.dec))) * DEG2RAD;

    const out = new Array(timeline.length);
    for (let i = 0; i < timeline.length; i++) {
        const item = timeline[i];
        const alt = altitudeOfJ2000(raDeg, decRad * RAD2DEG, item.ms, lat, lon);
        out[i] = {
            time: item.time,
            ms: item.ms,
            altitude: alt
        };
    }
    return out;
});

const effectiveMoonGraph = computed(() => {
    const timeline = baseGraphTimeline.value;
    if (timeline.length === 0) return [];
    if (
        backendGraphMatchesEvening.value &&
        Array.isArray(props.object?.moon_graph) &&
        props.object.moon_graph.length === timeline.length
    ) {
        return props.object.moon_graph;
    }
    if (!observerCoords.value) return [];
    const { lat, lon } = observerCoords.value;
    const out = new Array(timeline.length);
    for (let i = 0; i < timeline.length; i++) {
        const item = timeline[i];
        out[i] = {
            time: item.time,
            altitude: computeLunarAltitudeDeg(item.ms, lat, lon)
        };
    }
    return out;
});

const effectiveSunGraph = computed(() => {
    const timeline = baseGraphTimeline.value;
    if (timeline.length === 0) return [];
    if (
        backendGraphMatchesEvening.value &&
        Array.isArray(props.object?.sun_graph) &&
        props.object.sun_graph.length === timeline.length
    ) {
        return props.object.sun_graph;
    }
    if (!observerCoords.value) return [];
    const { lat, lon } = observerCoords.value;
    const sinLat = Math.sin(lat * DEG2RAD);
    const cosLat = Math.cos(lat * DEG2RAD);
    const out = new Array(timeline.length);
    for (let i = 0; i < timeline.length; i++) {
        const item = timeline[i];
        const sun = computeSolarEquatorial(item.ms);
        const haRad = (computeLstDeg(item.ms, lon) - sun.raDeg) * DEG2RAD;
        const sinAlt = sinLat * sun.sinDec + cosLat * sun.cosDec * Math.cos(haRad);
        out[i] = {
            time: item.time,
            altitude: Math.asin(Math.max(-1.0, Math.min(1.0, sinAlt))) * RAD2DEG
        };
    }
    return out;
});

const showMoon = ref(true);

const width = 300;
const height = 150; // Increased height
const maxAlt = 90;

const visibleMinAlt = computed(() => {
    const raw = props.clientSettings?.min_hours_altitude ?? props.settings?.min_altitude ?? 30;
    const val = Number(raw);
    return Number.isFinite(val) ? Math.max(0, Math.min(90, val)) : 30;
});

const visibleMinAltY = computed(() => {
    return height - (visibleMinAlt.value / maxAlt) * height;
});

// Interactive State
const hoverX = ref(null);
const hoverTime = ref(null);
const hoverAlt = ref(null);
const hoverSunAlt = ref(null);
const hoverZone = ref(null);

const getXFromMs = (targetMs) => {
    const timeline = baseGraphTimeline.value;
    if (!timeline || timeline.length < 2 || !Number.isFinite(targetMs)) return -1;

    const start = timeline[0].ms;
    const end = timeline[timeline.length - 1].ms;
    const range = end - start;
    if (range <= 0) return -1;

    const pct = (targetMs - start) / range;
    return pct * width;
};

const getX = (timeStr) => {
    const targetMs = new Date(timeStr).getTime();
    return getXFromMs(targetMs);
};

// Real-time "Now" position (when live night overlaps chart range)
const nowX = computed(() => {
    return getXFromMs(effectiveNowRefMs.value);
});

// Active observing / scrubbed time cursor position
const activeCursorX = computed(() => {
    return getXFromMs(activeTimeMs.value);
});

// Generate Time Ticks (Full hours and half hours)
const timeTicks = computed(() => {
    const timeline = baseGraphTimeline.value;
    if (!timeline || timeline.length < 2) return [];

    const startTime = timeline[0].ms;
    const endTime = timeline[timeline.length - 1].ms;
    const range = endTime - startTime;

    if (range <= 0) return [];

    const ticks = [];

    // Start at the next half-hour boundary
    let current = new Date(startTime);
    if (current.getMinutes() > 30) {
        current.setHours(current.getHours() + 1, 0, 0, 0);
    } else if (current.getMinutes() > 0) {
        current.setMinutes(30, 0, 0);
    } else {
        current.setMinutes(0, 0, 0);
    }

    while (current.getTime() <= endTime) {
        const t = current.getTime();
        const pct = (t - startTime) / range;
        const x = pct * width;

        const isFullHour = current.getMinutes() === 0;
        const label = isFullHour ? current.getHours() : null;

        ticks.push({
            x,
            label,
            isMajor: isFullHour
        });

        // Increment by 30 mins
        current.setTime(current.getTime() + 30 * 60 * 1000);
    }
    return ticks;
});

const getPath = (data, isMoon = false) => {
    if (!data || data.length === 0) return "";

    const stepX = width / (data.length - 1);
    let d = "";

    data.forEach((point, i) => {
        const x = i * stepX;
        const y = height - (Math.max(0, point.altitude) / maxAlt) * height;
        d += (i === 0 ? "M" : "L") + ` ${x} ${y}`;
    });

    if (!isMoon) {
        d += ` L ${width} ${height} L 0 ${height} Z`;
    }

    return d;
};

const objectPath = computed(() => {
    const graph = effectiveAltitudeGraph.value;
    if (!graph || graph.length === 0) return "";
    return getPath(graph);
});

const catalogRefPath = computed(() => {
    if (!hasCustomFovCoords.value || baseGraphTimeline.value.length === 0) return "";
    return getPath(baseGraphTimeline.value, true);
});

const moonPath = computed(() => {
    if (!showMoon.value || effectiveMoonGraph.value.length === 0) return "";
    return getPath(effectiveMoonGraph.value, true);
});

// The Sun chart spans the DAYTIME of the evening date, so its dawn twilight belongs
// to the previous night and its dusk twilight to the current one.
const previousNightTimes = computed(() => {
    if (!isSolarDaytimeChart.value || !observerCoords.value || !activeEvening.value) return null;
    const prev = shiftEvening(activeEvening.value, -1);
    const eph = computeNightEphemerisForEvening(prev.year, prev.month0, prev.day, observerCoords.value.lat, observerCoords.value.lon);
    return eph ? buildNightTimesFromEphemeris(eph) : null;
});

const nightZones = computed(() => {
    const current = effectiveNightTimes.value;
    if (!current) return [];
    const prev = previousNightTimes.value;
    const zoneSets = isSolarDaytimeChart.value && prev ? [prev, current] : [current];
    const allZones = [];
    for (const nt of zoneSets) allZones.push(...buildTwilightZones(nt));
    return allZones;
});

const buildTwilightZones = (nt) => {

    const zones = [];
    const mapZone = (key, color, opacity, label) => {
        if (nt[key] && nt[key].length === 2) {
            const x1 = Math.max(0, getX(nt[key][0]));
            const x2 = Math.min(width, getX(nt[key][1]));
            if (x2 > x1) {
                zones.push({ x: x1, width: x2 - x1, color, opacity, label });
            }
        }
    };

    // Map all twilight phases with increasing opacity/darkness
    mapZone('civil', '#3b82f6', 0.2, 'Civil');
    mapZone('nautical', '#2563eb', 0.3, 'Nautical');
    mapZone('astronomical', '#1d4ed8', 0.4, 'Astro');
    mapZone('night', '#1e3a8a', 0.5, 'Night');
    mapZone('astronomical_morn', '#1d4ed8', 0.4, 'Astro');
    mapZone('nautical_morn', '#2563eb', 0.3, 'Nautical');
    mapZone('civil_morn', '#3b82f6', 0.2, 'Civil');

    return zones;
};

const timeWindowInfo = computed(() => {
    return resolveEffectiveTimeWindow(props.clientSettings, effectiveNightTimes.value);
});

const timeWindowOverlay = computed(() => {
    const tw = timeWindowInfo.value;
    const pts = baseGraphTimeline.value;
    if (!tw.active || !pts || pts.length < 2) {
        return { excludedRects: [], boundaryLines: [] };
    }

    const n = pts.length;
    const stepX = width / (n - 1);
    const inFlags = pts.map(p => isTimestampInTimeWindow(p.time, tw.startMin, tw.endMin));

    const excludedRects = [];
    const boundaryLines = [];

    let currentExcludedStart = null;
    for (let i = 0; i < n; i++) {
        if (!inFlags[i]) {
            if (currentExcludedStart === null) {
                currentExcludedStart = i === 0 ? 0 : (i - 0.5) * stepX;
            }
        } else if (currentExcludedStart !== null) {
            const endX = (i - 0.5) * stepX;
            excludedRects.push({ x: currentExcludedStart, width: Math.max(0, endX - currentExcludedStart) });
            currentExcludedStart = null;
        }

        if (i > 0 && inFlags[i] !== inFlags[i - 1]) {
            boundaryLines.push((i - 0.5) * stepX);
        }
    }
    if (currentExcludedStart !== null) {
        excludedRects.push({ x: currentExcludedStart, width: Math.max(0, width - currentExcludedStart) });
    }

    return { excludedRects, boundaryLines };
});

const updateHoverFromClientX = (clientX, targetEl) => {
    const graph = effectiveAltitudeGraph.value;
    if (!props.object || !graph || graph.length === 0) return;

    const rect = targetEl.getBoundingClientRect();
    const x = clientX - rect.left;

    // Scale mouse/touch position to SVG coordinate system
    const scaleX = width / rect.width;
    const svgX = x * scaleX;

    // Constrain X
    const constrainedX = Math.max(0, Math.min(width, svgX));
    hoverX.value = constrainedX;

    // Calculate Time
    const timeline = baseGraphTimeline.value;
    const start = timeline.length > 0 ? timeline[0].ms : new Date(graph[0].time).getTime();
    const end = timeline.length > 0 ? timeline[timeline.length - 1].ms : new Date(graph[graph.length - 1].time).getTime();
    const range = end - start;
    const timeAtX = new Date(start + (constrainedX / width) * range);

    hoverTime.value = timeAtX.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

    // Calculate Altitude (approximate linear interpolation)
    const idx = (constrainedX / width) * (graph.length - 1);
    const i1 = Math.floor(idx);
    const i2 = Math.ceil(idx);
    const pct = idx - i1;

    if (graph[i1] && graph[i2]) {
        const alt1 = graph[i1].altitude;
        const alt2 = graph[i2].altitude;
        hoverAlt.value = (alt1 + (alt2 - alt1) * pct).toFixed(1);
    }

    const sunGraph = effectiveSunGraph.value;
    if (sunGraph && sunGraph[i1] && sunGraph[i2]) {
        const salt1 = sunGraph[i1].altitude;
        const salt2 = sunGraph[i2].altitude;
        hoverSunAlt.value = (salt1 + (salt2 - salt1) * pct).toFixed(1);
    } else {
        hoverSunAlt.value = null;
    }

    // Determine Twilight Zone
    let currentZone = 'Day';
    for (const z of nightZones.value) {
        if (constrainedX >= z.x && constrainedX <= z.x + z.width) {
            currentZone = z.label;
        }
    }
    hoverZone.value = currentZone;
};

const handleMouseMove = (e) => {
    updateHoverFromClientX(e.clientX, e.currentTarget);
};

const handleTouchMove = (e) => {
    if (e.touches && e.touches.length > 0) {
        updateHoverFromClientX(e.touches[0].clientX, e.currentTarget);
    }
};

const handleMouseLeave = () => {
    hoverX.value = null;
    hoverTime.value = null;
    hoverAlt.value = null;
    hoverSunAlt.value = null;
    hoverZone.value = null;
};
</script>

<template>
    <div class="altitude-wrapper">
        <div class="chart-header">
            <div class="chart-title-wrap">
                <span class="title">{{ isSolarDaytimeChart ? 'Daytime Solar Altitude' : 'Altitude & Visibility' }}</span>
                <span
                    v-if="eveningBadgeText"
                    class="chart-date-badge"
                    :title="`Showing ${isSolarDaytimeChart ? 'daytime of' : 'observing night of'} ${eveningBadgeText}`"
                >
                    📅 {{ eveningBadgeText }}
                </span>
            </div>
            <!-- Moved Legend Here -->
            <div class="legend-inline" v-if="object">
                 <span
                     v-if="hasCustomFovCoords"
                     class="fov-live-label"
                     :title="customCoordTooltip"
                 >⬚ FOV</span>
                 <span
                     class="target-label"
                     :class="{ 'is-ref': hasCustomFovCoords }"
                     :title="hasCustomFovCoords ? `Reference target: ${object.name}` : object.name"
                 >{{ hasCustomFovCoords ? '┄' : '■' }} {{ object.name }}</span>
                 <span v-if="showMoon" class="moon-label">■ Moon</span>
                 <span class="night-label" title="Civil, Nautical, Astro, Night">■ Twilights/Night</span>
                 <span
                     v-if="timeWindowInfo.active"
                     class="window-label"
                     :title="`Active Hour Range: ${timeWindowInfo.start} – ${timeWindowInfo.end}`"
                 >
                     ⏱ {{ timeWindowInfo.start }}–{{ timeWindowInfo.end }}
                 </span>
            </div>
            <div class="controls">
                <input type="checkbox" id="chkMoon" v-model="showMoon">
                <label for="chkMoon">Moon</label>
            </div>
        </div>
        <div class="chart-container">
             <svg 
                :viewBox="`0 0 ${width} ${height + 20}`" 
                preserveAspectRatio="none" 
                class="chart-svg"
                @mousemove="handleMouseMove"
                @mouseleave="handleMouseLeave"
                @touchstart.passive="handleTouchMove"
                @touchmove.prevent="handleTouchMove"
                @touchend="handleMouseLeave"
             >
                <g class="graph-area">
                    <!-- Night Zones -->
                    <rect
                        v-for="(z, i) in nightZones"
                        :key="i"
                        :x="z.x"
                        y="0"
                        :width="z.width"
                        :height="height"
                        :fill="z.color"
                        :fill-opacity="z.opacity"
                    />

                    <!-- Grid Lines -->
                    <line x1="0" :y1="height*0.33" :x2="width" :y2="height*0.33" stroke="#444" stroke-dasharray="4" />
                    <line x1="0" :y1="height*0.66" :x2="width" :y2="height*0.66" stroke="#444" stroke-dasharray="4" />
                    <line
                        v-if="visibleMinAlt > 0 && visibleMinAlt < 90"
                        x1="0"
                        :y1="visibleMinAltY"
                        :x2="width"
                        :y2="visibleMinAltY"
                        stroke="#10b981"
                        stroke-opacity="0.55"
                        stroke-width="1"
                        stroke-dasharray="3,3"
                    />

                    <!-- Horizon -->
                    <line x1="0" :y1="height" :x2="width" :y2="height" stroke="#666" stroke-width="2" />

                    <!-- Catalog Target Reference Outline (when FOV is offset/pinned elsewhere) -->
                    <path
                        v-if="catalogRefPath"
                        :d="catalogRefPath"
                        fill="none"
                        stroke="rgba(16, 185, 129, 0.48)"
                        stroke-width="1.4"
                        stroke-dasharray="3,3"
                    />

                    <!-- Active Target / Live Sensor FOV Graph -->
                    <path
                        v-if="objectPath"
                        :d="objectPath"
                        :fill="
                            hasCustomFovCoords
                                ? 'rgba(45, 212, 191, 0.34)'
                                : isSolarDaytimeChart
                                  ? 'rgba(245, 158, 11, 0.34)'
                                  : 'rgba(16, 185, 129, 0.4)'
                        "
                        :stroke="
                            hasCustomFovCoords
                                ? '#2dd4bf'
                                : isSolarDaytimeChart
                                  ? '#f59e0b'
                                  : '#10b981'
                        "
                        stroke-width="2"
                    />

                    <!-- Moon Graph -->
                    <path v-if="moonPath && object?.solar_id !== 'moon'" :d="moonPath" fill="none" stroke="#fbbf24" stroke-width="2" stroke-dasharray="5,2" />

                    <!-- Excluded Time Window Shading & Boundaries -->
                    <rect
                        v-for="(ex, idx) in timeWindowOverlay.excludedRects"
                        :key="`ex-${idx}`"
                        :x="ex.x"
                        y="0"
                        :width="ex.width"
                        :height="height"
                        fill="rgba(0, 0, 0, 0.52)"
                    />
                    <line
                        v-for="(bx, idx) in timeWindowOverlay.boundaryLines"
                        :key="`bx-${idx}`"
                        :x1="bx"
                        y1="0"
                        :x2="bx"
                        :y2="height"
                        stroke="#38bdf8"
                        stroke-width="1.2"
                        stroke-dasharray="3,2"
                    />
                    
                    <!-- Real-time Now Line (dashed red) -->
                    <line
                        v-if="nowX > 0 && nowX < width && (effectiveLiveFlag || Math.abs(nowX - activeCursorX) > 2)"
                        :x1="nowX"
                        y1="0"
                        :x2="nowX"
                        :y2="height"
                        stroke="#ef4444"
                        :stroke-opacity="effectiveLiveFlag ? 1 : 0.45"
                        stroke-width="1"
                        stroke-dasharray="2"
                    />

                    <!-- Scrubbed / Offset Observing Time Cursor (solid amber) -->
                    <g v-if="!effectiveLiveFlag && activeCursorX >= 0 && activeCursorX <= width">
                        <line
                            :x1="activeCursorX"
                            y1="0"
                            :x2="activeCursorX"
                            :y2="height"
                            stroke="#f59e0b"
                            stroke-width="1.4"
                        />
                        <polygon
                            :points="`${activeCursorX - 3.5},0 ${activeCursorX + 3.5},0 ${activeCursorX},5`"
                            fill="#f59e0b"
                        />
                    </g>

                    <!-- Hover Line -->
                    <line v-if="hoverX !== null" :x1="hoverX" y1="0" :x2="hoverX" :y2="height" stroke="#fff" stroke-width="1" />
                </g>

                <!-- Labels -->
                <text x="5" :y="height*0.33 + 4" fill="#888" font-size="10">60°</text>
                <text x="5" :y="height*0.66 + 4" fill="#888" font-size="10">30°</text>

                <!-- X-Axis Ticks & Labels -->
                <g>
                    <g v-for="(tick, i) in timeTicks" :key="i">
                        <!-- Tick Line -->
                        <line 
                            :x1="tick.x" 
                            :y1="height" 
                            :x2="tick.x" 
                            :y2="height + (tick.isMajor ? 5 : 3)" 
                            stroke="#666" 
                            :stroke-width="tick.isMajor ? 1.5 : 1" 
                        />
                        <!-- Label (Major only) -->
                        <text 
                            v-if="tick.label !== null" 
                            :x="tick.x" 
                            :y="height + 15" 
                            fill="#aaa" 
                            font-size="9" 
                            text-anchor="middle"
                        >{{ tick.label }}</text>
                    </g>
                </g>
                
                <!-- Hover Tooltip (Simulated with text/rect) -->
                <g v-if="hoverX !== null && hoverTime">
                    <rect :x="Math.min(width - 70, Math.max(0, hoverX - 35))" :y="10" width="70" :height="hoverSunAlt !== null ? 54 : 42" rx="4" fill="rgba(0,0,0,0.8)" stroke="#666" />
                    <text :x="Math.min(width - 35, Math.max(35, hoverX))" :y="22" fill="#fff" font-size="10" text-anchor="middle" font-weight="bold">{{ hoverTime }}</text>
                    <text :x="Math.min(width - 35, Math.max(35, hoverX))" :y="34" :fill="hasCustomFovCoords ? '#2dd4bf' : '#10b981'" font-size="10" text-anchor="middle">{{ hasCustomFovCoords ? 'FOV' : 'Alt' }}: {{ hoverAlt }}°</text>
                    <text v-if="hoverSunAlt !== null" :x="Math.min(width - 35, Math.max(35, hoverX))" :y="46" fill="#f59e0b" font-size="10" text-anchor="middle">Sun: {{ hoverSunAlt }}°</text>
                    <text :x="Math.min(width - 35, Math.max(35, hoverX))" :y="hoverSunAlt !== null ? 58 : 46" fill="#9ca3af" font-size="9" text-anchor="middle">{{ hoverZone }}</text>
                </g>
             </svg>
        </div>
    </div>
</template>

<style scoped>
.altitude-wrapper {
    background: #111827;
    border: 1px solid #374151;
    border-radius: 4px;
    padding: 10px;
    height: 100%;
    display: flex;
    flex-direction: column;
}
.chart-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 5px;
    font-size: 0.8rem;
    color: #9ca3af;
    gap: 8px;
}
.chart-title-wrap {
    display: inline-flex;
    align-items: center;
    gap: 6px;
}
.chart-date-badge {
    display: inline-flex;
    align-items: center;
    gap: 3px;
    padding: 1px 6px;
    border-radius: 4px;
    font-size: 0.68rem;
    font-weight: 700;
    color: #fcd34d;
    background: rgba(245, 158, 11, 0.16);
    border: 1px solid rgba(245, 158, 11, 0.42);
    white-space: nowrap;
}
.controls {
    display: flex;
    align-items: center;
    gap: 5px;
}
.chart-container {
    flex: 1;
    position: relative;
    min-height: 80px;
}
.chart-svg {
    width: 100%;
    height: 100%;
    cursor: crosshair;
}
.legend-inline {
    display: flex;
    gap: 10px;
    font-size: 0.75rem;
}
.target-label { color: #10b981; }
.target-label.is-ref { color: rgba(16, 185, 129, 0.72); }
.fov-live-label { color: #2dd4bf; font-weight: 600; cursor: help; }
.moon-label { color: #fbbf24; }
.night-label { color: #1e3a8a; font-weight: bold; cursor: help; }
.window-label { color: #38bdf8; font-weight: 600; cursor: help; }

@media (max-width: 768px) {
    .altitude-wrapper {
        padding: 6px 8px;
    }
    .chart-header {
        font-size: 0.72rem;
        margin-bottom: 3px;
        gap: 6px;
        flex-wrap: wrap;
    }
    .legend-inline {
        gap: 6px;
        font-size: 0.68rem;
    }
    .night-label {
        display: none;
    }
}
</style>
