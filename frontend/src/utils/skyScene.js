// Static sky-map scene resources shared across Sky Map open/close: star/constellation
// geometry from /sky_data.json, Milky Way nodes, grid polylines, glow sprites and a
// bounded text-measurement cache. Everything here is computed once and reused.
import { fetchSkyData, buildBoundingSphere } from './skyData.js';

const DEG2RAD = Math.PI / 180.0;

const STAR_COLORS = [
    [182, 212, 255], // 0: Blue-white O/B (Rigel, Alnitak)
    [220, 234, 255], // 1: Crisp white-blue A (Sirius, Vega)
    [255, 249, 238], // 2: Warm white F
    [255, 230, 184], // 3: Golden yellow G/K (Capella, Pollux)
    [255, 192, 136]  // 4: Orange-red K/M (Betelgeuse, Aldebaran)
];
const STAR_ALPHAS = [0.95, 0.68, 0.38];
export const STAR_BUCKET_STYLES = [];
for (let c = 0; c < STAR_COLORS.length; c++) {
    const [r, g, b] = STAR_COLORS[c];
    for (let a = 0; a < STAR_ALPHAS.length; a++) {
        STAR_BUCKET_STYLES.push(`rgba(${r}, ${g}, ${b}, ${STAR_ALPHAS[a]})`);
    }
}

let skyDataCache = null;
export let preparedSky = null;
export let starGlowSprites = null;
export let mwCloudSprite = null;
const gridGeometryCache = new Map(); // tierIndex -> { meridians, parallels }
const textWidthCache = new Map();    // `${fontKey}|${text}` -> number (bounded)
const TEXT_WIDTH_CACHE_MAX = 4000;

const getBvColorIndex = (bv) => {
    const v = Number.isFinite(bv) ? bv : 0.4;
    if (v < -0.1) return 0;
    if (v < 0.25) return 1;
    if (v < 0.6) return 2;
    if (v < 1.05) return 3;
    return 4;
};

export const getMeasuredTextWidth = (ctx, fontKey, text) => {
    const key = `${fontKey}|${text}`;
    const cached = textWidthCache.get(key);
    if (cached !== undefined) return cached;
    const w = ctx.measureText(text).width;
    if (textWidthCache.size >= TEXT_WIDTH_CACHE_MAX) textWidthCache.clear();
    textWidthCache.set(key, w);
    return w;
};

// --- OFFSCREEN SPRITES & PRECOMPUTED 3D SPHERICAL GEOMETRY ---
export const ensureSprites = () => {
    if (typeof document === 'undefined') return;

    if (!starGlowSprites) {
        starGlowSprites = STAR_COLORS.map(([r, g, b]) => {
            const sz = 48;
            const c = document.createElement('canvas');
            c.width = sz;
            c.height = sz;
            const gctx = c.getContext('2d');
            const half = sz * 0.5;
            const grad = gctx.createRadialGradient(half, half, 1.0, half, half, half);
            grad.addColorStop(0, `rgba(${r}, ${g}, ${b}, 0.52)`);
            grad.addColorStop(0.35, `rgba(${r}, ${g}, ${b}, 0.18)`);
            grad.addColorStop(1, `rgba(${r}, ${g}, ${b}, 0)`);
            gctx.fillStyle = grad;
            gctx.fillRect(0, 0, sz, sz);
            return c;
        });
    }

    if (!mwCloudSprite) {
        const sz = 96;
        const c = document.createElement('canvas');
        c.width = sz;
        c.height = sz;
        const gctx = c.getContext('2d');
        const half = sz * 0.5;
        const grad = gctx.createRadialGradient(half, half, 2, half, half, half);
        grad.addColorStop(0, 'rgba(154, 182, 236, 1.0)');
        grad.addColorStop(0.38, 'rgba(140, 168, 224, 0.52)');
        grad.addColorStop(0.72, 'rgba(125, 154, 212, 0.14)');
        grad.addColorStop(1, 'rgba(115, 145, 205, 0)');
        gctx.fillStyle = grad;
        gctx.fillRect(0, 0, sz, sz);
        mwCloudSprite = c;
    }
};

const buildMilkyWayNodes = () => {
    // J2000 Galactic-to-Equatorial basis constants
    const agp = 192.85948 * DEG2RAD;
    const dgp = 27.12825 * DEG2RAD;
    const lcp = 122.93192 * DEG2RAD;
    const sinDgp = Math.sin(dgp);
    const cosDgp = Math.cos(dgp);

    const galToXYZ = (lDeg, bDeg) => {
        const l = lDeg * DEG2RAD;
        const b = bDeg * DEG2RAD;
        const sinB = Math.sin(b);
        const cosB = Math.cos(b);
        const dl = lcp - l;
        const sinD = Math.max(-1.0, Math.min(1.0, sinB * sinDgp + cosB * cosDgp * Math.cos(dl)));
        const d = Math.asin(sinD);
        const y = cosB * Math.sin(dl);
        const x = cosDgp * sinB - sinDgp * cosB * Math.cos(dl);
        const a = agp + Math.atan2(y, x);
        const cd = Math.cos(d);
        return [cd * Math.cos(a), cd * Math.sin(a), sinD];
    };

    const nodes = [];
    // Spine + mottled flanking star-clouds around all 360° of the Galactic plane
    for (let i = 0; i < 90; i++) {
        const l = i * 4.0;
        // Brighter toward Galactic Center (l ~ 0°/360°), Cygnus (l ~ 80°), Carina/Crux (l ~ 290°)
        const gcWeight = Math.pow(Math.max(0, Math.cos(l * DEG2RAD)), 1.6);
        const cygWeight = Math.exp(-Math.pow((l - 78) / 28, 2)) * 0.45;
        const carWeight = Math.exp(-Math.pow((l - 292) / 26, 2)) * 0.5;
        const antiCenter = 0.32;
        const intensity = Math.min(1.0, antiCenter + gcWeight * 0.68 + cygWeight + carWeight);

        // Main diffuse Galactic spine
        const bJitter = Math.sin(i * 1.73) * 1.6;
        const [x0, y0, z0] = galToXYZ(l, bJitter);
        const rad0 = (9.5 + gcWeight * 6.5 + Math.cos(i * 1.1) * 1.8) * DEG2RAD;
        nodes.push(x0, y0, z0, rad0, 0.024 + intensity * 0.032);

        // Secondary flanking cloud puffs for natural mottled Milky Way texture
        const bFlank = (i % 2 === 0 ? 1 : -1) * (3.6 + Math.abs(Math.sin(i * 2.31)) * 3.4);
        const [x1, y1, z1] = galToXYZ(l + 2.0, bFlank);
        const rad1 = (6.8 + gcWeight * 4.2) * DEG2RAD;
        nodes.push(x1, y1, z1, rad1, 0.016 + intensity * 0.022);
    }

    return new Float32Array(nodes); // Stride 5: [x, y, z, radiusRad, alpha]
};

const prepareSkyGeometry = (data) => {
    if (!data) return null;
    if (preparedSky) return preparedSky;

    // 1. Stars -> Flat TypedArrays + compact bright & labeled subsets
    const rawStars = data.stars || [];
    const starCount = rawStars.length;
    const starXYZ = new Float32Array(starCount * 3);
    const starMag = new Float32Array(starCount);
    const starRadius = new Float32Array(starCount);
    const starBucket = new Uint8Array(starCount);
    const brightStars = [];
    const labeledStars = [];

    for (let i = 0; i < starCount; i++) {
        const st = rawStars[i];
        const a = st[0] * DEG2RAD;
        const d = st[1] * DEG2RAD;
        const mag = st[2];
        const cd = Math.cos(d);
        const o = i * 3;
        starXYZ[o] = cd * Math.cos(a);
        starXYZ[o + 1] = cd * Math.sin(a);
        starXYZ[o + 2] = Math.sin(d);
        starMag[i] = mag;

        const r = Math.max(0.55, Math.min(4.2, (5.9 - mag) * 0.56));
        starRadius[i] = r;

        const cIdx = getBvColorIndex(st[3]);
        const aIdx = mag < 2.6 ? 0 : mag < 4.5 ? 1 : 2;
        starBucket[i] = cIdx * 3 + aIdx;

        if (mag < 2.3) {
            brightStars.push({
                idx: i,
                mag,
                colorIdx: cIdx,
                haloMult: mag < 0.8 ? 4.4 : 3.1
            });
        }

        const properName = st[4] || '';
        const desig = st[5] || '';
        if ((properName || desig) && mag <= 4.45) {
            labeledStars.push({
                idx: i,
                mag,
                properName,
                desig,
                isBright: mag < 1.6
            });
        }
    }

    // 2. Constellation metadata & labels
    const nameById = new Map();
    const constLabels = [];
    for (const c of data.constellations || []) {
        nameById.set(c.id, c.name);
        const a = c.ra * DEG2RAD;
        const d = c.dec * DEG2RAD;
        const cd = Math.cos(d);
        constLabels.push({
            id: c.id,
            name: c.name,
            tracked: String(c.name).toUpperCase().split('').join(' '),
            rank: c.rank || 2,
            x: cd * Math.cos(a),
            y: cd * Math.sin(a),
            z: Math.sin(d)
        });
    }

    // 3. Constellation stick line segments with 3D bounding spheres
    const constLines = [];
    for (const c of data.constellation_lines || []) {
        for (const seg of c.lines || []) {
            if (!seg || seg.length < 2) continue;
            constLines.push(buildBoundingSphere(seg));
        }
    }

    // 4. Constellation boundary rings with 3D bounding spheres (used for drawing & instant lookup)
    const constBounds = [];
    for (const b of data.constellation_bounds || []) {
        const cname = nameById.get(b.id) || b.id;
        for (const ring of b.rings || []) {
            if (!ring || ring.length < 3) continue;
            const sphere = buildBoundingSphere(ring);
            sphere.id = b.id;
            sphere.name = cname;
            constBounds.push(sphere);
        }
    }

    // 5. Milky Way 3D cloud nodes
    const mwNodes = buildMilkyWayNodes();

    preparedSky = {
        starCount,
        starXYZ,
        starMag,
        starRadius,
        starBucket,
        brightStars,
        labeledStars,
        constLabels,
        constLines,
        constBounds,
        mwNodes
    };
    return preparedSky;
};

export const getGridGeometry = (fov) => {
    const tier = fov > 60 ? 0 : fov > 24 ? 1 : fov > 10 ? 2 : fov > 4 ? 3 : 4;
    const cached = gridGeometryCache.get(tier);
    if (cached) return cached;

    const raSteps = [30.0, 15.0, 7.5, 3.75, 1.25];
    const decSteps = [15.0, 10.0, 5.0, 2.0, 1.0];
    const decSamples = [4.0, 3.0, 2.0, 1.25, 0.75];
    const raSamples = [4.5, 3.5, 2.0, 1.25, 0.75];

    const raStepDeg = raSteps[tier];
    const decStepDeg = decSteps[tier];
    const decSample = decSamples[tier];
    const raSample = raSamples[tier];

    const meridians = [];
    const mCount = Math.floor(170.0 / decSample) + 1;
    for (let ra = 0; ra < 360 - 1e-5; ra += raStepDeg) {
        const a = ra * DEG2RAD;
        const ca = Math.cos(a);
        const sa = Math.sin(a);
        const xyz = new Float32Array(mCount * 3);
        let idx = 0;
        for (let k = 0; k < mCount; k++) {
            const dec = Math.min(85.0, -85.0 + k * decSample);
            const d = dec * DEG2RAD;
            const cd = Math.cos(d);
            xyz[idx++] = cd * ca;
            xyz[idx++] = cd * sa;
            xyz[idx++] = Math.sin(d);
        }
        meridians.push({ ra, xyz, count: mCount });
    }

    const parallels = [];
    const pCount = Math.floor(360.0 / raSample) + 1;
    for (let dec = -80; dec <= 80.001; dec += decStepDeg) {
        const d = dec * DEG2RAD;
        const cd = Math.cos(d);
        const sd = Math.sin(d);
        const xyz = new Float32Array(pCount * 3);
        let idx = 0;
        for (let k = 0; k < pCount; k++) {
            const ra = k === pCount - 1 ? 0.0 : k * raSample;
            const a = ra * DEG2RAD;
            xyz[idx++] = cd * Math.cos(a);
            xyz[idx++] = cd * Math.sin(a);
            xyz[idx++] = sd;
        }
        parallels.push({
            dec,
            isEquator: Math.abs(dec) < 0.01,
            xyz,
            count: pCount
        });
    }

    const built = { meridians, parallels };
    gridGeometryCache.set(tier, built);
    return built;
};

export const loadSkyData = async () => {
    if (preparedSky) return skyDataCache;
    const data = await fetchSkyData();
    if (data && !preparedSky) {
        skyDataCache = data;
        prepareSkyGeometry(data);
    }
    return data;
};
