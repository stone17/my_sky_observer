import { describe, expect, it, vi } from 'vitest';
import { findPhotosInFrame, placePhotoInFrame, placementToCss } from '../src/utils/targetPhotoBlend.js';

// userSkyImages.js touches window/localStorage at import time; give it a minimal window.
vi.stubGlobal('window', {
    localStorage: { getItem: () => null, setItem: () => {} },
    addEventListener: () => {},
    dispatchEvent: () => {},
    innerWidth: 1280
});
const { prepareUserSkyImageGeometry } = await import('../src/utils/userSkyImages.js');

const makePhoto = (overrides = {}) =>
    prepareUserSkyImageGeometry({
        id: 'p1',
        url: '/photo.jpg',
        mapped: true,
        ra: 83.82,
        dec: -5.39,
        fov_w: 1.0,
        fov_h: 0.5,
        rotation_deg: 0,
        flip_x: false,
        ...overrides
    });

describe('placePhotoInFrame', () => {
    it('centres a photo shot at the target, North up, East left', () => {
        const p = placePhotoInFrame(makePhoto(), 83.82, -5.39, 2.0);
        expect(p.cx).toBeCloseTo(0.5, 6);
        expect(p.cy).toBeCloseTo(0.5, 6);
        expect(p.width).toBeCloseTo(0.5, 3);
        expect(p.height).toBeCloseTo(0.25, 3);
        expect(p.a).toBeCloseTo(1, 6);
        expect(p.b).toBeCloseTo(0, 6);
        expect(p.c).toBeCloseTo(0, 6);
        expect(p.d).toBeCloseTo(1, 6);
    });

    it('rotates the image axes with the position angle', () => {
        const p = placePhotoInFrame(makePhoto({ rotation_deg: 90 }), 83.82, -5.39, 2.0);
        // Image-up points East (screen left), so the top→bottom axis runs left→right.
        expect(p.c).toBeCloseTo(1, 4);
        expect(p.d).toBeCloseTo(0, 4);
        // Image left→right then runs top→bottom... rotated 90° clockwise on screen.
        expect(p.a).toBeCloseTo(0, 4);
        expect(p.b).toBeCloseTo(-1, 4);
    });

    it('mirrors the horizontal axis for flipped photos', () => {
        const p = placePhotoInFrame(makePhoto({ flip_x: true }), 83.82, -5.39, 2.0);
        expect(p.a).toBeCloseTo(-1, 6);
        expect(p.d).toBeCloseTo(1, 6);
    });

    it('offsets a photo centred East of the target toward the left', () => {
        const p = placePhotoInFrame(makePhoto({ ra: 84.32, dec: 0 }), 83.82, 0, 2.0);
        expect(p.cx).toBeCloseTo(0.25, 3);
        expect(p.cy).toBeCloseTo(0.5, 4);
    });

    it('returns null for photos outside the frame or unmapped', () => {
        expect(placePhotoInFrame(makePhoto({ ra: 100 }), 83.82, -5.39, 2.0)).toBeNull();
        expect(placePhotoInFrame(makePhoto({ mapped: false }), 83.82, -5.39, 2.0)).toBeNull();
        expect(placePhotoInFrame(makePhoto(), 83.82, -5.39, 0)).toBeNull();
    });

    it('keeps photos that only partly overlap the frame', () => {
        // Photo centre 1.2° East: its 1° width reaches 0.7° East, inside the 1° half-frame.
        const p = placePhotoInFrame(makePhoto({ ra: 85.02, dec: 0 }), 83.82, 0, 2.0);
        expect(p).not.toBeNull();
        expect(p.cx).toBeLessThan(0);
    });
});

describe('placementToCss / findPhotosInFrame', () => {
    it('builds a box centred on the placement', () => {
        const css = placementToCss({ cx: 0.5, cy: 0.5, width: 0.5, height: 0.25, a: 1, b: 0, c: 0, d: 1 });
        expect(css.left).toBe('25.0000%');
        expect(css.top).toBe('37.5000%');
        expect(css.width).toBe('50.0000%');
        expect(css.height).toBe('25.0000%');
        expect(css.transform).toBe('matrix(1.000000, 0.000000, 0.000000, 1.000000, 0, 0)');
    });

    it('filters to visible overlapping photos and keeps draw order', () => {
        const wide = makePhoto({ id: 'wide', url: '/w.jpg', fov_w: 3, fov_h: 2 });
        const close = makePhoto({ id: 'close', url: '/c.jpg' });
        const far = makePhoto({ id: 'far', url: '/f.jpg', ra: 200 });
        const hidden = makePhoto({ id: 'hidden', url: '/h.jpg', visible: false });
        const found = findPhotosInFrame([wide, close, far, hidden], 83.82, -5.39, 2.0);
        expect(found.map((f) => f.photo.id)).toEqual(['wide', 'close']);
    });
});
