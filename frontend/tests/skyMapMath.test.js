import { describe, expect, it } from 'vitest';
import {
    computeAltAzFromRaDec,
    computeRaDecFromAltAz,
    formatAzCompass,
    formatDecDms,
    formatRaHms,
    makeHorizontalBasis
} from '../src/utils/skyMapMath.js';
import { altitudeOfJ2000 } from '../src/utils/observingTime.js';

const T = Date.UTC(2026, 6, 1, 4, 0, 0);

describe('sky map readouts', () => {
    it('formats RA/Dec with carry and wrap', () => {
        expect(formatRaHms(0)).toBe('00h 00m 00s');
        expect(formatRaHms(83.8221)).toBe('05h 35m 17s');
        expect(formatRaHms(359.99999)).toBe('00h 00m 00s');
        expect(formatRaHms(-15)).toBe('23h 00m 00s');
        expect(formatDecDms(-5.391)).toBe('−05° 23′');
        expect(formatDecDms(41.9999)).toBe('+42° 00′');
    });

    it('formats azimuth with 16-point compass sectors', () => {
        expect(formatAzCompass(0)).toBe('0° N');
        expect(formatAzCompass(359)).toBe('359° N');
        expect(formatAzCompass(-90)).toBe('270° W');
        expect(formatAzCompass(200)).toBe('200° SSW');
    });
});

describe('horizontal basis', () => {
    const horiz = makeHorizontalBasis(45, -75, T);

    it('round-trips RA/Dec through Alt/Az', () => {
        for (const [ra, dec] of [[10, 20], [200, -10], [359.5, 60], [83.8, -5.4]]) {
            const { altDeg, azDeg } = computeAltAzFromRaDec(ra, dec, horiz);
            const back = computeRaDecFromAltAz(altDeg, azDeg, horiz);
            expect(Math.abs(((back.ra - ra + 540) % 360) - 180)).toBeLessThan(1e-6);
            expect(back.dec).toBeCloseTo(dec, 6);
        }
    });

    it('puts the celestial pole due north at the observer latitude', () => {
        const { altDeg, azDeg } = computeAltAzFromRaDec(0, 89.99, horiz);
        expect(altDeg).toBeCloseTo(45, 0);
        expect(Math.min(azDeg, 360 - azDeg)).toBeLessThan(1);
    });

    it('agrees with the exact precession-aware altitude to within the documented residual', () => {
        for (const [ra, dec] of [[279.23, 38.78], [10.68, 41.27], [250.4, 36.5], [120, -30]]) {
            const approx = computeAltAzFromRaDec(ra, dec, horiz).altDeg;
            expect(Math.abs(approx - altitudeOfJ2000(ra, dec, T, 45, -75))).toBeLessThan(0.2);
        }
    });
});
