// Pure sky-map coordinate math and readout formatters (no DOM / Vue state).
import { computeLstJ2000Deg } from './observingTime.js';

const DEG2RAD = Math.PI / 180.0;
const RAD2DEG = 180.0 / Math.PI;

export const wrapRaDeg = (ra) => {
    let r = Number(ra) % 360.0;
    if (r < 0) r += 360.0;
    return r;
};

export const clampDecDeg = (dec) => Math.max(-89.99, Math.min(89.99, Number(dec)));
export const clampAltDeg = (alt) => Math.max(-89.5, Math.min(89.5, Number(alt)));
export const MS_PER_SIDEREAL_RAD = (86400000.0 * RAD2DEG) / 360.98564736629;

export const angularDistanceDeg = (ra1, dec1, ra2, dec2) => {
    const a1 = ra1 * DEG2RAD;
    const d1 = dec1 * DEG2RAD;
    const a2 = ra2 * DEG2RAD;
    const d2 = dec2 * DEG2RAD;
    const cosC =
        Math.sin(d1) * Math.sin(d2) +
        Math.cos(d1) * Math.cos(d2) * Math.cos(a2 - a1);
    return Math.acos(Math.max(-1.0, Math.min(1.0, cosC))) * RAD2DEG;
};

export const formatRaHms = (raDeg) => {
    const norm = wrapRaDeg(raDeg);
    const totalSec = Math.round((norm / 15.0) * 3600.0);
    const h = Math.floor(totalSec / 3600) % 24;
    const m = Math.floor((totalSec % 3600) / 60);
    const s = totalSec % 60;
    return `${String(h).padStart(2, '0')}h ${String(m).padStart(2, '0')}m ${String(s).padStart(2, '0')}s`;
};

export const formatDecDms = (decDeg) => {
    const clamped = Math.max(-90, Math.min(90, Number(decDeg)));
    const sign = clamped >= 0 ? '+' : '−';
    const totalArcmin = Math.round(Math.abs(clamped) * 60.0);
    const d = Math.floor(totalArcmin / 60);
    const m = totalArcmin % 60;
    return `${sign}${String(d).padStart(2, '0')}° ${String(m).padStart(2, '0')}′`;
};

export const COMPASS_POINTS = [
    { label: 'N', azDeg: 0, major: true },
    { label: 'NE', azDeg: 45, major: false },
    { label: 'E', azDeg: 90, major: true },
    { label: 'SE', azDeg: 135, major: false },
    { label: 'S', azDeg: 180, major: true },
    { label: 'SW', azDeg: 225, major: false },
    { label: 'W', azDeg: 270, major: true },
    { label: 'NW', azDeg: 315, major: false }
].map((p) => ({
    ...p,
    sinAz: Math.sin(p.azDeg * DEG2RAD),
    cosAz: Math.cos(p.azDeg * DEG2RAD)
}));

const COMPASS_SECTORS_16 = [
    'N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE',
    'S', 'SSW', 'SW', 'WSW', 'W', 'WNW', 'NW', 'NNW'
];

export const formatAltDeg = (altDeg) => {
    const sign = altDeg >= 0 ? '+' : '−';
    return `${sign}${Math.abs(altDeg).toFixed(1)}°`;
};

export const formatAzCompass = (azDeg) => {
    const norm = wrapRaDeg(azDeg);
    const idx = Math.round(norm / 22.5) % 16;
    return `${Math.round(norm)}° ${COMPASS_SECTORS_16[idx]}`;
};

export const makeHorizontalBasis = (latDeg, lonDeg, timeMs) => {
    const clampedLat = Math.max(-89.999, Math.min(89.999, latDeg));
    const phi = clampedLat * DEG2RAD;
    // Stars/catalog are J2000; refer the sidereal angle to the J2000 equinox.
    const theta = computeLstJ2000Deg(timeMs, lonDeg) * DEG2RAD;
    const sinP = Math.sin(phi);
    const cosP = Math.cos(phi);
    const sinT = Math.sin(theta);
    const cosT = Math.cos(theta);

    return {
        // Zenith unit vector Z
        Zx: cosP * cosT,
        Zy: cosP * sinT,
        Zz: sinP,
        // Horizontal due-North tangent vector Nh
        Nhx: -sinP * cosT,
        Nhy: -sinP * sinT,
        Nhz: cosP,
        // Horizontal due-East tangent vector Eh (Ehz = 0)
        Ehx: -sinT,
        Ehy: cosT
    };
};

export const computeAltAzFromRaDec = (raDeg, decDeg, horiz) => {
    const a = raDeg * DEG2RAD;
    const d = decDeg * DEG2RAD;
    const cd = Math.cos(d);
    const x = cd * Math.cos(a);
    const y = cd * Math.sin(a);
    const z = Math.sin(d);

    const sinAlt = Math.max(-1.0, Math.min(1.0, x * horiz.Zx + y * horiz.Zy + z * horiz.Zz));
    const altDeg = Math.asin(sinAlt) * RAD2DEG;
    const eastComp = x * horiz.Ehx + y * horiz.Ehy;
    const northComp = x * horiz.Nhx + y * horiz.Nhy + z * horiz.Nhz;
    const azDeg = wrapRaDeg(Math.atan2(eastComp, northComp) * RAD2DEG);
    return { altDeg, azDeg };
};

export const computeRaDecFromAltAz = (altDeg, azDeg, horiz) => {
    const alt = altDeg * DEG2RAD;
    const az = azDeg * DEG2RAD;
    const sinAlt = Math.sin(alt);
    const cosAlt = Math.cos(alt);
    const sinAz = Math.sin(az);
    const cosAz = Math.cos(az);
    const hx = cosAz * horiz.Nhx + sinAz * horiz.Ehx;
    const hy = cosAz * horiz.Nhy + sinAz * horiz.Ehy;
    const hz = cosAz * horiz.Nhz;
    const x = cosAlt * hx + sinAlt * horiz.Zx;
    const y = cosAlt * hy + sinAlt * horiz.Zy;
    const z = Math.max(-1.0, Math.min(1.0, cosAlt * hz + sinAlt * horiz.Zz));
    return {
        ra: wrapRaDeg(Math.atan2(y, x) * RAD2DEG),
        dec: clampDecDeg(Math.asin(z) * RAD2DEG)
    };
};
