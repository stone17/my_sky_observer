// 48-patch spherical bounding-cone partition (6 Dec bands x 8 RA sectors) used for
// O(1) culling of atlas tiles, cached survey images and user photos.
// Single shared implementation (previously copy-pasted in three files).

const DEG2RAD = Math.PI / 180.0;

export const PATCH_DEC_BINS = 6;
export const PATCH_RA_BINS = 8;
export const PATCH_COUNT = PATCH_DEC_BINS * PATCH_RA_BINS;

export const patchCx = new Float64Array(PATCH_COUNT);
export const patchCy = new Float64Array(PATCH_COUNT);
export const patchCz = new Float64Array(PATCH_COUNT);
export const patchRadius = new Float64Array(PATCH_COUNT);
export const patchCosR = new Float64Array(PATCH_COUNT);
export const patchSinR = new Float64Array(PATCH_COUNT);

(() => {
    const SAMPLES = 12;
    for (let dBin = 0; dBin < PATCH_DEC_BINS; dBin++) {
        const decMin = -90.0 + dBin * 30.0;
        const decMax = decMin + 30.0;
        for (let rBin = 0; rBin < PATCH_RA_BINS; rBin++) {
            const raMin = rBin * 45.0;
            const raMax = raMin + 45.0;
            const pid = dBin * PATCH_RA_BINS + rBin;

            let sx = 0;
            let sy = 0;
            let sz = 0;
            for (let di = 0; di <= SAMPLES; di++) {
                const d = (decMin + ((decMax - decMin) * di) / SAMPLES) * DEG2RAD;
                const cd = Math.cos(d);
                const sd = Math.sin(d);
                for (let ri = 0; ri <= SAMPLES; ri++) {
                    const a = (raMin + ((raMax - raMin) * ri) / SAMPLES) * DEG2RAD;
                    sx += cd * Math.cos(a);
                    sy += cd * Math.sin(a);
                    sz += sd;
                }
            }
            const len = Math.hypot(sx, sy, sz) || 1.0;
            const cx = sx / len;
            const cy = sy / len;
            const cz = sz / len;

            let minDot = 1.0;
            for (let di = 0; di <= SAMPLES; di++) {
                const d = (decMin + ((decMax - decMin) * di) / SAMPLES) * DEG2RAD;
                const cd = Math.cos(d);
                const sd = Math.sin(d);
                for (let ri = 0; ri <= SAMPLES; ri++) {
                    if (di > 0 && di < SAMPLES && ri > 0 && ri < SAMPLES) continue;
                    const a = (raMin + ((raMax - raMin) * ri) / SAMPLES) * DEG2RAD;
                    const dot = cx * cd * Math.cos(a) + cy * cd * Math.sin(a) + cz * sd;
                    if (dot < minDot) minDot = dot;
                }
            }
            // +0.065 rad (~3.7 deg) safety margin for wide-FOV tiles near patch borders
            const rad = Math.min(Math.PI, Math.acos(Math.max(-1.0, Math.min(1.0, minDot))) + 0.065);
            patchCx[pid] = cx;
            patchCy[pid] = cy;
            patchCz[pid] = cz;
            patchRadius[pid] = rad;
            patchCosR[pid] = Math.cos(rad);
            patchSinR[pid] = Math.sin(rad);
        }
    }
})();

export const getSkyPatchId = (raDeg, decDeg) => {
    let r = Number(raDeg) % 360.0;
    if (r < 0) r += 360.0;
    const rBin = Math.min(PATCH_RA_BINS - 1, Math.max(0, (r / 45.0) | 0));
    const dClamped = Math.max(-90.0, Math.min(89.999, Number(decDeg)));
    const dBin = Math.min(PATCH_DEC_BINS - 1, Math.max(0, ((dClamped + 90.0) / 30.0) | 0));
    return dBin * PATCH_RA_BINS + rBin;
};
