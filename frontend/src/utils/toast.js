import { ref } from 'vue';

export const activeToasts = ref([]);
let nextToastId = 1;

/**
 * Push a toast message. Per agent.md guidelines, error toasts never auto-dismiss
 * and always display a manual close (✕) button.
 */
export const pushToast = (message, { title = '', type = 'error', autoCloseMs = 0 } = {}) => {
    const cleanMsg = String(message || '').trim();
    if (!cleanMsg) return null;

    const existing = activeToasts.value.find(
        (t) => t.type === type && t.message === cleanMsg && t.title === title
    );
    if (existing) {
        return existing.id;
    }

    const id = nextToastId++;
    const item = {
        id,
        title: String(title || '').trim(),
        message: cleanMsg,
        type
    };
    activeToasts.value = [...activeToasts.value.slice(-5), item];

    if (type !== 'error' && autoCloseMs > 0) {
        setTimeout(() => {
            dismissToast(id);
        }, autoCloseMs);
    }
    return id;
};

export const pushErrorToast = (message, title = 'Error') =>
    pushToast(message, { title, type: 'error', autoCloseMs: 0 });

export const dismissToast = (id) => {
    activeToasts.value = activeToasts.value.filter((t) => t.id !== id);
};

/**
 * Human-readable message for a failed fetch Response: FastAPI's `detail` when present
 * (string or validation list), otherwise `fallback (HTTP status)`.
 */
export const describeHttpError = async (res, fallback = 'Request failed') => {
    let detail = '';
    try {
        const body = await res.clone().json();
        const d = body?.detail;
        if (typeof d === 'string') detail = d;
        else if (Array.isArray(d)) detail = d.map((x) => x?.msg || String(x)).join('; ');
    } catch {
        // Non-JSON error body
    }
    return detail || `${fallback} (HTTP ${res.status})`;
};
