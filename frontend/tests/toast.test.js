import { describe, expect, it } from 'vitest';
import { activeToasts, describeHttpError, dismissToast, pushErrorToast } from '../src/utils/toast.js';

const resp = (status, body) =>
    new Response(typeof body === 'string' ? body : JSON.stringify(body), { status });

describe('describeHttpError', () => {
    it('uses FastAPI detail strings and validation lists', async () => {
        expect(await describeHttpError(resp(403, { detail: 'Disabled in server mode' }))).toBe('Disabled in server mode');
        expect(await describeHttpError(resp(422, { detail: [{ msg: 'a' }, { msg: 'b' }] }))).toBe('a; b');
    });

    it('falls back to the status code for non-JSON bodies', async () => {
        expect(await describeHttpError(resp(502, '<html>'), 'Saving failed')).toBe('Saving failed (HTTP 502)');
    });
});

describe('error toasts', () => {
    it('persist until dismissed and de-duplicate', () => {
        const id = pushErrorToast('boom', 'X');
        expect(pushErrorToast('boom', 'X')).toBe(id);
        expect(activeToasts.value.filter((t) => t.message === 'boom')).toHaveLength(1);
        dismissToast(id);
        expect(activeToasts.value.some((t) => t.id === id)).toBe(false);
    });
});
