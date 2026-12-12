import { describe, expect, it } from 'vitest';
import { isListNavBlocked, pushKeyLayer } from '../src/utils/keyboardLayers.js';

describe('keyboard layers and target-list navigation', () => {
    it('allows list navigation with no overlay open', () => {
        expect(isListNavBlocked()).toBe(false);
    });

    it('blocks list navigation behind a modal layer', () => {
        const pop = pushKeyLayer(() => {});
        expect(isListNavBlocked()).toBe(true);
        pop();
        expect(isListNavBlocked()).toBe(false);
    });

    it('lets the Sky Map layer pass list navigation through', () => {
        const pop = pushKeyLayer(() => {}, { allowListNav: true });
        expect(isListNavBlocked()).toBe(false);
        pop();
    });

    it('blocks again when a modal is stacked on top of the Sky Map', () => {
        const popMap = pushKeyLayer(() => {}, { allowListNav: true });
        const popModal = pushKeyLayer(() => {});
        expect(isListNavBlocked()).toBe(true);
        popModal();
        expect(isListNavBlocked()).toBe(false);
        popMap();
    });
});
