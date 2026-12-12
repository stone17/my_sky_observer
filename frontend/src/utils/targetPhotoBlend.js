// Places the user's plate-solved photos inside the Target View frame.
//
// The Target View shows a square gnomonic (TAN) image centred on the target, North up,
// East left. A photo's prepared geometry (see prepareUserSkyImageGeometry) holds unit
// vectors for its centre and four edge midpoints; projecting those through the frame's
// tangent plane gives an affine placement (centre + image axes) that CSS can draw with
// one matrix() transform.

import { makeTangentBasis } from './gnomonic.js';
import { RAD2DEG } from './observingTime.js';

// Skip points this close to 90° from the frame centre: TAN blows up there.
const MIN_COS_FROM_CENTER = 0.2;
// Photos smaller than this fraction of the frame width are invisible noise.
const MIN_SPAN_FRAC = 0.01;
// Photos larger than this many frame widths are too coarse to be worth drawing.
const MAX_SPAN_FRAC = 60.0;

const projectPointToFrame = (vx, vy, vz, basis, fovDeg) => {
    const cosC = vx * basis.tx + vy * basis.ty + vz * basis.tz;
    if (cosC < MIN_COS_FROM_CENTER) return null;
    const xiDeg = ((vx * basis.ex + vy * basis.ey + vz * basis.ez) / cosC) * RAD2DEG;
    const etaDeg = ((vx * basis.nx + vy * basis.ny + vz * basis.nz) / cosC) * RAD2DEG;
    // Frame fractions: (0,0) top-left, (1,1) bottom-right; East is left, North is up.
    return { x: 0.5 - xiDeg / fovDeg, y: 0.5 - etaDeg / fovDeg };
};

/**
 * Affine placement of one prepared photo in a frame centred at (centerRa, centerDec)
 * spanning fovDeg on each side, or null when the photo does not overlap the frame.
 *
 * Returns { cx, cy, width, height, a, b, c, d } in frame fractions: the photo is a
 * width × height box centred at (cx, cy), rotated/flipped by the 2×2 matrix [a c; b d]
 * whose columns are the photo's unit left→right and top→bottom axes on screen.
 */
export const placePhotoInFrame = (photo, centerRa, centerDec, fovDeg) => {
    if (!photo?.mapped || !(fovDeg > 0)) return null;
    if (!Number.isFinite(centerRa) || !Number.isFinite(centerDec)) return null;

    const basis = makeTangentBasis(centerRa, centerDec);
    const p0 = projectPointToFrame(photo.tx, photo.ty, photo.tz, basis, fovDeg);
    const pL = projectPointToFrame(photo.lx, photo.ly, photo.lz, basis, fovDeg);
    const pR = projectPointToFrame(photo.rx, photo.ry, photo.rz, basis, fovDeg);
    const pT = projectPointToFrame(photo.topX, photo.topY, photo.topZ, basis, fovDeg);
    const pB = projectPointToFrame(photo.botX, photo.botY, photo.botZ, basis, fovDeg);
    if (!p0 || !pL || !pR || !pT || !pB) return null;

    const ux = pR.x - pL.x;
    const uy = pR.y - pL.y;
    const vx = pB.x - pT.x;
    const vy = pB.y - pT.y;
    const width = Math.hypot(ux, uy);
    const height = Math.hypot(vx, vy);
    const span = Math.max(width, height);
    if (span < MIN_SPAN_FRAC || span > MAX_SPAN_FRAC) return null;

    // Axis-aligned bounds of the four corners must intersect the unit frame.
    const hx = 0.5 * (Math.abs(ux) + Math.abs(vx));
    const hy = 0.5 * (Math.abs(uy) + Math.abs(vy));
    if (p0.x + hx <= 0 || p0.x - hx >= 1 || p0.y + hy <= 0 || p0.y - hy >= 1) return null;

    return {
        cx: p0.x,
        cy: p0.y,
        width,
        height,
        a: ux / width,
        b: uy / width,
        c: vx / height,
        d: vy / height
    };
};

/** CSS for an absolutely positioned element drawing `placement` inside the frame box. */
export const placementToCss = (placement) => {
    const { cx, cy, width, height, a, b, c, d } = placement;
    const pct = (v) => `${(v * 100).toFixed(4)}%`;
    return {
        left: pct(cx - 0.5 * width),
        top: pct(cy - 0.5 * height),
        width: pct(width),
        height: pct(height),
        transform: `matrix(${a.toFixed(6)}, ${b.toFixed(6)}, ${c.toFixed(6)}, ${d.toFixed(6)}, 0, 0)`
    };
};

/**
 * Photos overlapping the frame, in draw order (input order is kept, so pass the list
 * widest-first and close-ups land on top). Each entry: { photo, placement }.
 */
export const findPhotosInFrame = (photos, centerRa, centerDec, fovDeg) => {
    if (!Array.isArray(photos) || photos.length === 0) return [];
    const result = [];
    for (const photo of photos) {
        if (!photo?.url || photo.visible === false || photo.removed) continue;
        const placement = placePhotoInFrame(photo, centerRa, centerDec, fovDeg);
        if (placement) result.push({ photo, placement });
    }
    return result;
};
