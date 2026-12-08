import { describe, expect, it } from 'vitest';
import { buildDsoFilterConfig, passesDsoFilters, valueAt } from '../src/utils/targetFilters.js';

const obj = (over = {}) => ({ type: 'Galaxy', mag: 9, maj_ax: 10, max_altitude: 60, ...over });

describe('buildDsoFilterConfig', () => {
    it('respects an explicit zero minimum altitude', () => {
        expect(buildDsoFilterConfig({ min_altitude: 0 }).minAlt).toBe(0);
        expect(buildDsoFilterConfig({}).minAlt).toBe(30);
        expect(buildDsoFilterConfig({ min_altitude: 'junk' }).minAlt).toBe(30);
    });

    it('builds type sets and the reject-all sentinel', () => {
        expect(buildDsoFilterConfig({}, { selected_types: ['Galaxy'] }).typeSet.has('Galaxy')).toBe(true);
        expect(buildDsoFilterConfig({}, { selected_types: [] }).typeSet).toBeNull();
        const none = buildDsoFilterConfig({}, { selected_types: ['__NONE__', 'Galaxy'] });
        expect(none.rejectAllTypes).toBe(true);
        expect(none.typeSet).toBeNull();
    });
});

describe('passesDsoFilters', () => {
    const base = buildDsoFilterConfig({ min_altitude: 30 }, { max_magnitude: 10, min_size: 5, min_hours: 2 });

    it('accepts an object meeting every rule', () => {
        expect(passesDsoFilters(obj(), base, 3, 50)).toBe(true);
    });

    it('applies each threshold', () => {
        expect(passesDsoFilters(obj(), base, 1, 50)).toBe(false);
        expect(passesDsoFilters(obj(), base, 3, 20)).toBe(false);
        expect(passesDsoFilters(obj({ mag: 11 }), base, 3, 50)).toBe(false);
        expect(passesDsoFilters(obj({ maj_ax: 2 }), base, 3, 50)).toBe(false);
    });

    it('falls back to max_altitude when no night peak is available', () => {
        expect(passesDsoFilters(obj({ max_altitude: 20 }), base, 3, undefined)).toBe(false);
        expect(passesDsoFilters(obj({ max_altitude: 40 }), base, 3, NaN)).toBe(true);
    });

    it('handles missing values according to the N/A toggles', () => {
        const strict = buildDsoFilterConfig({}, { filter_na_mag: false, filter_na_size: false, filter_na_hours: false });
        expect(passesDsoFilters(obj({ mag: 99 }), strict, 3, 50)).toBe(false);
        expect(passesDsoFilters(obj({ maj_ax: 0 }), strict, 3, 50)).toBe(false);
        expect(passesDsoFilters(obj(), strict, undefined, 50)).toBe(false);
        const lax = buildDsoFilterConfig({}, {});
        expect(passesDsoFilters(obj({ mag: 99, maj_ax: 0 }), lax, undefined, 50)).toBe(true);
    });

    it('skips disabled rules', () => {
        const off = buildDsoFilterConfig({ min_altitude: 80 }, { filter_active_alt: false });
        expect(passesDsoFilters(obj(), off, 3, 10)).toBe(true);
    });

    it('filters by type', () => {
        const cfg = buildDsoFilterConfig({}, { selected_types: ['Nebula'] });
        expect(passesDsoFilters(obj(), cfg, 3, 50)).toBe(false);
        expect(passesDsoFilters(obj({ type: 'Nebula' }), cfg, 3, 50)).toBe(true);
    });
});

describe('valueAt', () => {
    it('guards bounds and missing arrays', () => {
        const a = new Float32Array([1, 2]);
        expect(valueAt(a, 1, -1)).toBe(2);
        expect(valueAt(a, 2, -1)).toBe(-1);
        expect(valueAt(a, undefined, -1)).toBe(-1);
        expect(valueAt(null, 0, -1)).toBe(-1);
    });
});
