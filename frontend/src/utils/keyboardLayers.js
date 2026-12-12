// Keyboard focus layers for stacked overlays (Sky Map -> Ephemeris / Photos modals).
//
// Only the topmost layer receives keydown events, so Escape closes exactly one
// overlay. Target-list arrow-key navigation is blocked behind an overlay unless the
// topmost layer opts in with { allowListNav: true } (the Sky Map does: cycling
// targets there re-centres the map on the next target).

const layers = [];
let nextLayerId = 1;
let listening = false;

const dispatch = (e) => {
    const top = layers[layers.length - 1];
    if (top) top.onKeyDown(e);
};

const ensureListener = () => {
    if (listening || typeof window === 'undefined') return;
    window.addEventListener('keydown', dispatch);
    listening = true;
};

/** Register an overlay. Returns a function that removes it again. */
export const pushKeyLayer = (onKeyDown, { allowListNav = false } = {}) => {
    ensureListener();
    const layer = { id: nextLayerId++, onKeyDown, allowListNav: Boolean(allowListNav) };
    layers.push(layer);
    return () => {
        const idx = layers.findIndex((l) => l.id === layer.id);
        if (idx >= 0) layers.splice(idx, 1);
    };
};

/** True when the topmost overlay should stop target-list arrow-key navigation. */
export const isListNavBlocked = () => {
    const top = layers[layers.length - 1];
    return Boolean(top && !top.allowListNav);
};

/** Bind a layer to a boolean source (ref/getter) using Vue's watch. */
export const useKeyLayerWhile = (watchFn, isOpenSource, onKeyDown) => {
    let pop = null;
    watchFn(
        isOpenSource,
        (open) => {
            if (open && !pop) pop = pushKeyLayer(onKeyDown);
            else if (!open && pop) {
                pop();
                pop = null;
            }
        },
        { immediate: true }
    );
    return () => {
        if (pop) pop();
        pop = null;
    };
};
