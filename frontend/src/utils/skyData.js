// Shared /sky_data.json loader and spherical polygon helpers used by both the
// sky map renderer and the solar-system constellation lookup.

const DEG2RAD = Math.PI / 180.0;

let skyDataPromise = null;

/** Fetch /sky_data.json once per page; failed loads are retried on the next call. */
export const fetchSkyData = () => {
    if (typeof fetch === 'undefined') return Promise.resolve(null);
    if (!skyDataPromise) {
        skyDataPromise = fetch('/sky_data.json')
            .then((r) => {
                if (!r.ok) throw new Error(`HTTP ${r.status}`);
                return r.json();
            })
            .catch((err) => {
                skyDataPromise = null;
                console.error('Failed to load sky_data.json:', err);
                return null;
            });
    }
    return skyDataPromise;
};

/**
 * Unit-vector polyline/ring with a bounding cone around its mean direction.
 * @param {Array<[number, number]>} coords [raDeg, decDeg] vertices
 */
export const buildBoundingSphere = (coords) => {
    const n = coords.length;
    const xyz = new Float32Array(n * 3);
    let sx = 0;
    let sy = 0;
    let sz = 0;

    for (let i = 0; i < n; i++) {
        const a = coords[i][0] * DEG2RAD;
        const d = coords[i][1] * DEG2RAD;
        const cd = Math.cos(d);
        const x = cd * Math.cos(a);
        const y = cd * Math.sin(a);
        const z = Math.sin(d);
        const o = i * 3;
        xyz[o] = x;
        xyz[o + 1] = y;
        xyz[o + 2] = z;
        sx += x;
        sy += y;
        sz += z;
    }

    const len = Math.hypot(sx, sy, sz);
    let cx = 0;
    let cy = 0;
    let cz = 1;
    let minDot = -1.0;

    if (len > 1e-6) {
        cx = sx / len;
        cy = sy / len;
        cz = sz / len;
        minDot = 1.0;
        for (let i = 0; i < n; i++) {
            const o = i * 3;
            const dot = xyz[o] * cx + xyz[o + 1] * cy + xyz[o + 2] * cz;
            if (dot < minDot) minDot = dot;
        }
    }

    const clampedDot = Math.max(-1.0, Math.min(1.0, minDot));
    const radiusRad = Math.acos(clampedDot);
    return {
        xyz,
        count: n,
        cx,
        cy,
        cz,
        radiusRad,
        cosR: clampedDot,
        sinR: Math.sin(radiusRad),
        pipMinDot: Math.cos(Math.min(Math.PI, radiusRad + 0.02))
    };
};

/** Unit vector for (raDeg, decDeg). */
export const unitVector = (raDeg, decDeg) => {
    const a = raDeg * DEG2RAD;
    const d = decDeg * DEG2RAD;
    const cd = Math.cos(d);
    return { x: cd * Math.cos(a), y: cd * Math.sin(a), z: Math.sin(d) };
};

/**
 * First ring (from buildBoundingSphere) containing the point, via a gnomonic
 * point-in-polygon test centered on the query; null if none.
 */
export const findContainingRing = (rings, raDeg, decDeg) => {
    if (!rings || !Number.isFinite(raDeg) || !Number.isFinite(decDeg)) return null;
    const a0 = raDeg * DEG2RAD;
    const d0 = decDeg * DEG2RAD;
    const sinA0 = Math.sin(a0);
    const cosA0 = Math.cos(a0);
    const sinD0 = Math.sin(d0);
    const cosD0 = Math.cos(d0);

    const qx = cosD0 * cosA0;
    const qy = cosD0 * sinA0;
    const qz = sinD0;
    const ex = -sinA0;
    const ey = cosA0;
    const nx = -sinD0 * cosA0;
    const ny = -sinD0 * sinA0;
    const nz = cosD0;

    for (let b = 0; b < rings.length; b++) {
        const ring = rings[b];
        // Single dot product rejects most rings immediately
        if (qx * ring.cx + qy * ring.cy + qz * ring.cz < ring.pipMinDot) continue;

        const xyz = ring.xyz;
        const n = ring.count;
        const lastO = (n - 1) * 3;
        const prevCos = xyz[lastO] * qx + xyz[lastO + 1] * qy + xyz[lastO + 2] * qz;
        if (prevCos <= 0.05) continue;

        let xj = (xyz[lastO] * ex + xyz[lastO + 1] * ey) / prevCos;
        let yj = (xyz[lastO] * nx + xyz[lastO + 1] * ny + xyz[lastO + 2] * nz) / prevCos;
        let inside = false;
        let valid = true;

        for (let i = 0; i < n; i++) {
            const o = i * 3;
            const vx = xyz[o];
            const vy = xyz[o + 1];
            const vz = xyz[o + 2];
            const cosC = vx * qx + vy * qy + vz * qz;
            if (cosC <= 0.05) {
                valid = false;
                break;
            }
            const xi = (vx * ex + vy * ey) / cosC;
            const yi = (vx * nx + vy * ny + vz * nz) / cosC;
            if (yi > 0 !== yj > 0 && 0 < ((xj - xi) * -yi) / (yj - yi + 1e-15) + xi) {
                inside = !inside;
            }
            xj = xi;
            yj = yi;
        }
        if (valid && inside) return ring;
    }
    return null;
};

/** Item from `points` ({x,y,z}) with the largest dot product against the query direction. */
export const nearestByDirection = (points, raDeg, decDeg) => {
    if (!points || points.length === 0) return null;
    const q = unitVector(raDeg, decDeg);
    let best = null;
    let bestDot = -2.0;
    for (let i = 0; i < points.length; i++) {
        const c = points[i];
        const dot = q.x * c.x + q.y * c.y + q.z * c.z;
        if (dot > bestDot) {
            bestDot = dot;
            best = c;
        }
    }
    return best;
};
