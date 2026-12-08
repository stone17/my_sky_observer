import { describe, expect, it } from 'vitest';
import {
    altitudeOfJ2000,
    computeLstDeg,
    computeLstJ2000Deg,
    eveningDayDiff,
    eveningFromKey,
    getObservingEveningDate,
    precessionMatrixJ2000ToDate,
    shiftEvening,
    timeInEvening,
    zenithJ2000
} from '../src/utils/observingTime.js';

// vite.config.js pins TZ=America/New_York for the test run (DST starts 2026-03-08 02:00).
const local = (y, m1, d, hh = 0, mm = 0) => new Date(y, m1 - 1, d, hh, mm, 0, 0).getTime();
const D2R = Math.PI / 180;

describe('observing evenings', () => {
    it('uses the local timezone pinned by the config', () => {
        expect(new Date(local(2026, 7, 1, 12)).getTimezoneOffset()).toBe(240);
        expect(new Date(local(2026, 1, 1, 12)).getTimezoneOffset()).toBe(300);
    });

    it('assigns post-midnight times to the previous evening', () => {
        expect(getObservingEveningDate(local(2026, 3, 8, 1, 30)).key).toBe('2026-03-07');
        expect(getObservingEveningDate(local(2026, 3, 7, 21, 0)).key).toBe('2026-03-07');
        expect(getObservingEveningDate(local(2026, 1, 1, 3, 0)).key).toBe('2025-12-31');
    });

    it('parses keys and rejects malformed ones', () => {
        expect(eveningFromKey('2026-03-07')).toEqual({ year: 2026, month0: 2, day: 7, key: '2026-03-07' });
        expect(eveningFromKey('2026-3-7')).toBeNull();
        expect(eveningFromKey('')).toBeNull();
    });

    it('steps by calendar days across DST and year boundaries', () => {
        const e = eveningFromKey('2026-03-07');
        expect(shiftEvening(e, 1).key).toBe('2026-03-08');
        expect(shiftEvening(e, 2).key).toBe('2026-03-09');
        expect(shiftEvening(eveningFromKey('2026-11-01'), -1).key).toBe('2026-10-31');
        expect(shiftEvening(eveningFromKey('2026-12-31'), 1).key).toBe('2027-01-01');
        expect(eveningDayDiff(e, shiftEvening(e, 30))).toBe(30);
        expect(eveningDayDiff(eveningFromKey('2026-03-08'), eveningFromKey('2026-03-07'))).toBe(-1);
    });

    it('timeInEvening keeps wall-clock time and always resolves back to the evening', () => {
        const e = eveningFromKey('2026-03-07');
        const evening = new Date(timeInEvening(e, local(2026, 6, 1, 23, 15)));
        expect([evening.getDate(), evening.getHours(), evening.getMinutes()]).toEqual([7, 23, 15]);

        const morning = new Date(timeInEvening(e, local(2026, 6, 1, 1, 45)));
        expect([morning.getDate(), morning.getHours(), morning.getMinutes()]).toEqual([8, 1, 45]);

        // 02:30 does not exist on 2026-03-08 in New York; the result must still map to the evening.
        for (let h = 0; h < 24; h++) {
            const t = timeInEvening(e, local(2026, 6, 1, h, 30));
            expect(getObservingEveningDate(t).key).toBe('2026-03-07');
        }
    });

    it('stepping +1 day from a morning time is never a no-op', () => {
        const now = local(2026, 3, 8, 6, 0); // morning: evening is 03-07
        const cur = getObservingEveningDate(now);
        const next = shiftEvening(cur, 1);
        expect(getObservingEveningDate(timeInEvening(next, now)).key).toBe('2026-03-08');
    });
});

describe('sidereal time and precession', () => {
    const J2000_MS = Date.UTC(2000, 0, 1, 12, 0, 0);
    const T2026_MS = Date.UTC(2026, 6, 1, 4, 0, 0);

    it('GMST at J2000.0 matches the IAU expression constant', () => {
        expect(computeLstDeg(J2000_MS, 0)).toBeCloseTo(280.46061837, 6);
        expect(computeLstDeg(J2000_MS, 90)).toBeCloseTo(10.46061837, 6);
    });

    it('precession matrix is identity at J2000 and orthonormal later', () => {
        const I = precessionMatrixJ2000ToDate(J2000_MS);
        expect(I.xx).toBeCloseTo(1, 12);
        expect(I.yy).toBeCloseTo(1, 12);
        expect(I.zz).toBeCloseTo(1, 12);
        expect(I.xy).toBeCloseTo(0, 12);

        const P = precessionMatrixJ2000ToDate(T2026_MS);
        const rows = [
            [P.xx, P.xy, P.xz],
            [P.yx, P.yy, P.yz],
            [P.zx, P.zy, P.zz]
        ];
        for (let i = 0; i < 3; i++) {
            for (let j = 0; j < 3; j++) {
                const dot = rows[i][0] * rows[j][0] + rows[i][1] * rows[j][1] + rows[i][2] * rows[j][2];
                expect(dot).toBeCloseTo(i === j ? 1 : 0, 12);
            }
        }
        // The J2000 pole has moved by theta ~ 0.145 deg by mid-2026.
        const poleTiltDeg = Math.acos(P.zz) / D2R;
        expect(poleTiltDeg).toBeGreaterThan(0.14);
        expect(poleTiltDeg).toBeLessThan(0.15);
    });

    it('altitudeOfJ2000 equals the classic formula applied to precessed coordinates', () => {
        const lat = 40.7;
        const lon = -74.0;
        const P = precessionMatrixJ2000ToDate(T2026_MS);
        const lst = computeLstDeg(T2026_MS, lon) * D2R;
        for (const [ra, dec] of [[279.2347, 38.7837], [83.82, -5.39], [10.68, 41.27], [0.5, 0.2], [359.5, -20]]) {
            const cd = Math.cos(dec * D2R);
            const v = [cd * Math.cos(ra * D2R), cd * Math.sin(ra * D2R), Math.sin(dec * D2R)];
            const w = [
                P.xx * v[0] + P.xy * v[1] + P.xz * v[2],
                P.yx * v[0] + P.yy * v[1] + P.yz * v[2],
                P.zx * v[0] + P.zy * v[1] + P.zz * v[2]
            ];
            const raD = Math.atan2(w[1], w[0]);
            const decD = Math.asin(w[2]);
            const sinAlt =
                Math.sin(lat * D2R) * Math.sin(decD) + Math.cos(lat * D2R) * Math.cos(decD) * Math.cos(lst - raD);
            expect(altitudeOfJ2000(ra, dec, T2026_MS, lat, lon)).toBeCloseTo(Math.asin(sinAlt) / D2R, 6);
        }
    });

    it('zenith is a unit vector and the J2000 LST approximation lands near it', () => {
        const lat = 52.0;
        const lon = 13.4;
        const z = zenithJ2000(T2026_MS, lat, lon);
        expect(Math.hypot(z.x, z.y, z.z)).toBeCloseTo(1, 12);
        const ra = computeLstJ2000Deg(T2026_MS, lon);
        // Residual of the RA-only approximation is the ~0.15 deg theta tilt.
        expect(altitudeOfJ2000(ra, lat, T2026_MS, lat, lon)).toBeGreaterThan(89.75);
    });

    it('Polaris altitude tracks observer latitude', () => {
        for (const lat of [20, 45, 65]) {
            const alt = altitudeOfJ2000(37.954, 89.264, T2026_MS, lat, 0);
            expect(Math.abs(alt - lat)).toBeLessThan(1.2);
        }
    });
});
