import { describe, expect, it } from 'vitest';
import {
    angularSeparationDeg,
    deprojectTan,
    projectTan,
    wrapDeltaRa,
    wrapRa
} from '../src/utils/gnomonic.js';
import { PATCH_COUNT, getSkyPatchId, patchCosR, patchCx, patchCy, patchCz } from '../src/utils/skyPatches.js';
import { buildBoundingSphere, findContainingRing, nearestByDirection, unitVector } from '../src/utils/skyData.js';

describe('gnomonic', () => {
    it('wraps RA and RA differences', () => {
        expect(wrapRa(-10)).toBe(350);
        expect(wrapRa(360)).toBe(0);
        expect(wrapRa(725)).toBe(5);
        expect(wrapDeltaRa(350)).toBe(-10);
        expect(wrapDeltaRa(-350)).toBe(10);
        expect(wrapDeltaRa(180)).toBe(-180);
    });

    it('measures separations across RA 0', () => {
        expect(angularSeparationDeg(359.5, 0, 0.5, 0)).toBeCloseTo(1, 9);
        expect(angularSeparationDeg(0, 89, 180, 89)).toBeCloseTo(2, 9);
    });

    it('round-trips project/deproject, including near RA 0 and the poles', () => {
        const centers = [[0.2, 10], [359.8, -30], [120, 89.5], [250, -89.95], [180, 0]];
        for (const [ra0, dec0] of centers) {
            for (const [dxi, deta] of [[0.5, 0.3], [-1.2, 0.8], [0, -2]]) {
                const p = deprojectTan(dxi, deta, ra0, dec0);
                const back = projectTan(p.ra, p.dec, ra0, dec0);
                expect(back.xi).toBeCloseTo(dxi, 8);
                expect(back.eta).toBeCloseTo(deta, 8);
                expect(p.ra).toBeGreaterThanOrEqual(0);
                expect(p.ra).toBeLessThan(360);
            }
        }
    });

    it('orients xi East and eta North and rejects the far hemisphere', () => {
        const e = projectTan(11, 0, 10, 0);
        expect(e.xi).toBeGreaterThan(0);
        expect(Math.abs(e.eta)).toBeLessThan(1e-9);
        expect(projectTan(10, 1, 10, 0).eta).toBeGreaterThan(0);
        expect(projectTan(190, 0, 10, 0)).toBeNull();
    });
});

describe('sky patch grid', () => {
    it('returns valid ids at the edges', () => {
        for (const [ra, dec] of [[0, -90], [359.999, 90], [-0.001, 0], [360, 45]]) {
            const id = getSkyPatchId(ra, dec);
            expect(id).toBeGreaterThanOrEqual(0);
            expect(id).toBeLessThan(PATCH_COUNT);
        }
        expect(getSkyPatchId(359.999, 90)).toBe(PATCH_COUNT - 1);
    });

    it("every point lies inside its patch's bounding cone", () => {
        for (let ra = 0; ra < 360; ra += 7.3) {
            for (let dec = -90; dec <= 90; dec += 4.1) {
                const id = getSkyPatchId(ra, dec);
                const v = unitVector(ra, dec);
                const dot = v.x * patchCx[id] + v.y * patchCy[id] + v.z * patchCz[id];
                expect(dot).toBeGreaterThanOrEqual(patchCosR[id]);
            }
        }
    });
});

describe('constellation ring lookup', () => {
    const square = (ra, dec, h) => [
        [ra - h, dec - h],
        [ra + h, dec - h],
        [ra + h, dec + h],
        [ra - h, dec + h]
    ];

    it('finds the containing ring and nothing outside', () => {
        const a = Object.assign(buildBoundingSphere(square(40, 10, 5)), { code: 'A' });
        const b = Object.assign(buildBoundingSphere(square(80, -20, 5)), { code: 'B' });
        expect(findContainingRing([a, b], 41, 11)?.code).toBe('A');
        expect(findContainingRing([a, b], 78, -22)?.code).toBe('B');
        expect(findContainingRing([a, b], 60, 0)).toBeNull();
        expect(findContainingRing([a, b], NaN, 0)).toBeNull();
    });

    it('handles rings straddling RA 0', () => {
        const ring = Object.assign(buildBoundingSphere([[355, -5], [5, -5], [5, 5], [355, 5]]), { code: 'Z' });
        expect(findContainingRing([ring], 359.5, 1)?.code).toBe('Z');
        expect(findContainingRing([ring], 0.5, -1)?.code).toBe('Z');
        expect(findContainingRing([ring], 10, 0)).toBeNull();
    });

    it('nearestByDirection picks the closest centroid', () => {
        const pts = [{ code: 'N', ...unitVector(0, 80) }, { code: 'E', ...unitVector(90, 0) }];
        expect(nearestByDirection(pts, 80, 10).code).toBe('E');
        expect(nearestByDirection(pts, 200, 70).code).toBe('N');
        expect(nearestByDirection([], 0, 0)).toBeNull();
    });
});
