import { describe, expect, it } from 'vitest';
import { parseIniOrWcsSidecarJs } from '../src/utils/userSkyImages.js';
import { interpolateEphemerisAtTime, prepareEphemerisRecord } from '../src/utils/skyViewOptions.js';

const SCALE = 1.0 / 3600; // 1 arcsec/px

describe('ASTAP .ini / .wcs sidecars', () => {
    const ini = [
        'PLTSOLVD=T',
        'CRVAL1=83.82',
        'CRVAL2=-5.39',
        'CRPIX1=1000.5',
        'CRPIX2=750.5',
        `CD1_1=${-SCALE}`,
        'CD1_2=0',
        'CD2_1=0',
        `CD2_2=${SCALE}`,
        'WARNING=solution a=b, check',
        'COMMENT=x=y'
    ].join('\r\n');

    it('parses a solved INI (values may contain "=")', () => {
        const fp = parseIniOrWcsSidecarJs(ini, false, 2000, 1500);
        expect(fp).not.toBeNull();
        expect(fp.ra).toBeCloseTo(83.82, 3);
        expect(fp.dec).toBeCloseTo(-5.39, 3);
        expect(fp.fov_w).toBeCloseTo(2000 / 3600, 3);
        expect(fp.fov_h).toBeCloseTo(1500 / 3600, 3);
        expect(fp.meta_source).toBe('astap_ini');
        expect(fp.is_plate_solved).toBe(true);
    });

    it('returns null for unsolved images', () => {
        expect(parseIniOrWcsSidecarJs(ini.replace('PLTSOLVD=T', 'PLTSOLVD=F'), false, 2000, 1500)).toBeNull();
    });

    it('rescales when the solved dimensions differ from the displayed image', () => {
        const fp = parseIniOrWcsSidecarJs(`${ini}\nDIMENSIONS=2000 x 1500`, false, 1000, 750);
        expect(fp.fov_w).toBeCloseTo(2000 / 3600, 3);
        expect(fp.ra).toBeCloseTo(83.82, 3);
    });

    it('parses 80-column FITS WCS cards', () => {
        const card = (k, v) => `${k.padEnd(8)}= ${String(v).padStart(20)} / comment`.padEnd(80);
        const wcs = [
            card('CTYPE1', "'RA---TAN'"),
            card('CTYPE2', "'DEC--TAN'"),
            card('CRVAL1', 10.68),
            card('CRVAL2', 41.27),
            card('CRPIX1', 500.5),
            card('CRPIX2', 500.5),
            card('CD1_1', -SCALE),
            card('CD1_2', 0),
            card('CD2_1', 0),
            card('CD2_2', SCALE),
            card('IMAGEW', 1000),
            card('IMAGEH', 1000)
        ].join('');
        const fp = parseIniOrWcsSidecarJs(wcs, true, 1000, 1000);
        expect(fp.ra).toBeCloseTo(10.68, 3);
        expect(fp.dec).toBeCloseTo(41.27, 3);
        expect(fp.meta_source).toBe('sidecar_wcs');
    });
});

describe('ephemeris interpolation', () => {
    const rec = prepareEphemerisRecord({
        points: [
            { time: '2026-01-01T02:00:00Z', ra: 359.0, dec: 0, mag: 10 },
            { time: '2026-01-01T00:00:00Z', ra: 358.0, dec: 0, mag: 9 },
            { time: '2026-01-01T04:00:00Z', ra: 1.0, dec: 2, mag: null },
            { time: 'bad', ra: 1, dec: 1 }
        ]
    });
    const t = (h) => Date.UTC(2026, 0, 1, h, 0, 0);

    it('drops invalid samples and sorts by time', () => {
        expect(rec.preparedPoints.map((p) => p.ra)).toEqual([358, 359, 1]);
        expect(rec.startMs).toBe(t(0));
        expect(rec.stopMs).toBe(t(4));
    });

    it('interpolates across RA 0 along the short arc', () => {
        const p = interpolateEphemerisAtTime(rec, t(3), {});
        expect(p.dec).toBeGreaterThan(0.9);
        expect(p.dec).toBeLessThan(1.1);
        expect(p.ra > 359.5 || p.ra < 0.5).toBe(true);
        expect(p.mag).toBe(10);
    });

    it('clamps to the ends and flags far-out-of-range times', () => {
        const before = interpolateEphemerisAtTime(rec, t(0) - 30 * 60000, {});
        expect(before.ra).toBe(358);
        expect(before.inRange).toBe(true);
        expect(interpolateEphemerisAtTime(rec, t(10), {}).inRange).toBe(false);
    });
});
