// Keyboard focus layers for stacked overlays (Sky Map -> Ephemeris / Photos modals).
//
// Only the topmost layer receives keydown events, so Escape closes exactly one
// overlay and list arrow-key navigation does not fire behind an open overlay.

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
export const pushKeyLayer = (onKeyDown) => {
    ensureListener();
    const layer = { id: nextLayerId++, onKeyDown };
    layers.push(layer);
    return () => {
        const idx = layers.findIndex((l) => l.id === layer.id);
        if (idx >= 0) layers.splice(idx, 1);
    };
};

/** True while any overlay (modal / sky map) owns the keyboard. */
export const hasOpenKeyLayer = () => layers.length > 0;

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
