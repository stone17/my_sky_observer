/**
 * Shared deep-sky target filter rules.
 *
 * App.vue (filtered count + batch-download list) and ObjectList.vue (visible list)
 * both use these helpers so that "Download N filtered" always matches what the list
 * applies. The backend receives the resulting names explicitly when downloading.
 */

const num = (v, fallback) => {
    const n = Number(v);
    return Number.isFinite(n) ? n : fallback;
};

/**
 * Normalise filter settings once per recompute. Uses `??` (not `||`) so a deliberate
 * 0 (e.g. min_altitude = 0°) is respected instead of snapping back to the default.
 */
export const buildDsoFilterConfig = (settings = {}, clientSettings = {}) => {
    const cs = clientSettings || {};
    const minAlt = num(settings?.min_altitude, 30);
    const selectedTypes = Array.isArray(cs.selected_types) ? cs.selected_types : [];
    const rejectAllTypes = selectedTypes.includes('__NONE__');
    return {
        minAlt,
        activeAlt: cs.filter_active_alt !== false,
        naAlt: cs.filter_na_alt !== false,
        minHrs: num(cs.min_hours, 0),
        minHoursAlt: num(cs.min_hours_altitude, minAlt),
        activeHrs: cs.filter_active_hours !== false,
        naHrs: cs.filter_na_hours !== false,
        maxMag: num(cs.max_magnitude, 12),
        activeMag: cs.filter_active_mag !== false,
        naMag: cs.filter_na_mag !== false,
        minSize: num(cs.min_size, 0),
        activeSize: cs.filter_active_size !== false,
        naSize: cs.filter_na_size !== false,
        rejectAllTypes,
        typeSet: !rejectAllTypes && selectedTypes.length > 0 ? new Set(selectedTypes) : null
    };
};

const isMissing = (v) => v === undefined || v === null || (typeof v === 'number' && Number.isNaN(v));

/**
 * Applies type / hours / altitude / magnitude / size rules to one DSO.
 * @param {object} o           catalog object
 * @param {object} cfg         result of buildDsoFilterConfig
 * @param {number} hours       hours visible for the active night (or undefined)
 * @param {number} peakAlt     night-time peak altitude (falls back to o.max_altitude)
 */
export const passesDsoFilters = (o, cfg, hours, peakAlt) => {
    if (cfg.rejectAllTypes) return false;
    if (cfg.typeSet && !cfg.typeSet.has(o.type)) return false;

    if (cfg.activeHrs) {
        const naHrs = isMissing(hours) || hours < 0;
        if (naHrs) {
            if (!cfg.naHrs) return false;
        } else if (cfg.minHrs > 0 && hours < cfg.minHrs) {
            return false;
        }
    }

    if (cfg.activeAlt) {
        const alt = isMissing(peakAlt) ? o.max_altitude : peakAlt;
        if (isMissing(alt)) {
            if (!cfg.naAlt) return false;
        } else if (alt < cfg.minAlt) {
            return false;
        }
    }

    if (cfg.activeMag) {
        const naMag = isMissing(o.mag) || o.mag >= 99;
        if (naMag) {
            if (!cfg.naMag) return false;
        } else if (o.mag > cfg.maxMag) {
            return false;
        }
    }

    if (cfg.activeSize) {
        const naSize = isMissing(o.maj_ax) || o.maj_ax === 0;
        if (naSize) {
            if (!cfg.naSize) return false;
        } else if (cfg.minSize > 0 && o.maj_ax < cfg.minSize) {
            return false;
        }
    }
    return true;
};

/** Value at catalog index `i` of a typed array, or `fallback` when unavailable. */
export const valueAt = (arr, i, fallback) => (arr && i !== undefined && i >= 0 && i < arr.length ? arr[i] : fallback);
