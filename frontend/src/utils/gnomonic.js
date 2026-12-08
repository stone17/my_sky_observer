// Gnomonic (TAN) tangent-plane projection shared by the sky atlas, user photo WCS
// and the Framing view. Matches backend/sky_atlas.py:_make_tangent_basis.

const DEG2RAD = Math.PI / 180.0;
const RAD2DEG = 180.0 / Math.PI;

export const wrapRa = (ra) => {
    let r = Number(ra) % 360.0;
    if (r < 0) r += 360.0;
    return r >= 360.0 ? 0.0 : r;
};

export const clampDec = (dec) => Math.max(-90.0, Math.min(90.0, Number(dec)));

/** Wrap an RA difference into [-180, 180). */
export const wrapDeltaRa = (dRa) => ((((Number(dRa) + 180.0) % 360.0) + 360.0) % 360.0) - 180.0;

export const angularSeparationDeg = (ra1, dec1, ra2, dec2) => {
    const d1 = dec1 * DEG2RAD;
    const d2 = dec2 * DEG2RAD;
    const cosC =
        Math.sin(d1) * Math.sin(d2) +
        Math.cos(d1) * Math.cos(d2) * Math.cos((ra2 - ra1) * DEG2RAD);
    return Math.acos(Math.max(-1.0, Math.min(1.0, cosC))) * RAD2DEG;
};

/**
 * Orthonormal tangent basis [T, E, N], bit-for-bit with the backend including the
 * exact North (+90) and South (-90) celestial poles.
 */
export const makeTangentBasis = (raDeg, decDeg) => {
    if (decDeg >= 89.9999) {
        return { tx: 0.0, ty: 0.0, tz: 1.0, ex: 0.0, ey: 1.0, ez: 0.0, nx: -1.0, ny: 0.0, nz: 0.0 };
    }
    if (decDeg <= -89.9999) {
        return { tx: 0.0, ty: 0.0, tz: -1.0, ex: 0.0, ey: 1.0, ez: 0.0, nx: 1.0, ny: 0.0, nz: 0.0 };
    }
    const a = raDeg * DEG2RAD;
    const d = decDeg * DEG2RAD;
    const sa = Math.sin(a);
    const ca = Math.cos(a);
    const sd = Math.sin(d);
    const cd = Math.cos(d);
    return {
        tx: cd * ca, ty: cd * sa, tz: sd,
        ex: -sa, ey: ca, ez: 0.0,
        nx: -sd * ca, ny: -sd * sa, nz: cd
    };
};

/**
 * Project (ra, dec) onto the tangent plane at (ra0, dec0).
 * Returns standard coordinates in degrees: xi toward East, eta toward North,
 * or null when the point is on the far hemisphere.
 */
export const projectTan = (ra, dec, ra0, dec0) => {
    const b = makeTangentBasis(ra0, dec0);
    const a = ra * DEG2RAD;
    const d = dec * DEG2RAD;
    const cd = Math.cos(d);
    const vx = cd * Math.cos(a);
    const vy = cd * Math.sin(a);
    const vz = Math.sin(d);
    const cosC = vx * b.tx + vy * b.ty + vz * b.tz;
    if (cosC <= 1e-9) return null;
    return {
        xi: ((vx * b.ex + vy * b.ey + vz * b.ez) / cosC) * RAD2DEG,
        eta: ((vx * b.nx + vy * b.ny + vz * b.nz) / cosC) * RAD2DEG
    };
};

/** Inverse of projectTan: standard coordinates (deg) -> wrapped RA, valid Dec. */
export const deprojectTan = (xi, eta, ra0, dec0) => {
    const b = makeTangentBasis(ra0, dec0);
    const x = xi * DEG2RAD;
    const y = eta * DEG2RAD;
    const vx = b.tx + x * b.ex + y * b.nx;
    const vy = b.ty + x * b.ey + y * b.ny;
    const vz = b.tz + x * b.ez + y * b.nz;
    const norm = Math.hypot(vx, vy, vz) || 1;
    const dec = Math.asin(Math.max(-1, Math.min(1, vz / norm))) * RAD2DEG;
    const ra = Math.atan2(vy, vx) * RAD2DEG;
    return { ra: wrapRa(ra), dec: clampDec(dec) };
};
