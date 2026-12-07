<script setup>
import { activeToasts, dismissToast } from '../utils/toast.js';
</script>

<template>
    <div
        v-if="activeToasts.length > 0"
        class="toast-stack"
        role="region"
        aria-live="assertive"
        aria-label="Notifications"
    >
        <div
            v-for="t in activeToasts"
            :key="t.id"
            class="toast-card"
            :class="`is-${t.type}`"
            role="alert"
        >
            <div class="toast-content">
                <div v-if="t.title" class="toast-title">{{ t.title }}</div>
                <div class="toast-message">{{ t.message }}</div>
            </div>
            <button
                type="button"
                class="toast-close-btn"
                @click="dismissToast(t.id)"
                title="Dismiss notification"
                aria-label="Close notification"
            >
                ✕
            </button>
        </div>
    </div>
</template>

<style scoped>
.toast-stack {
    position: fixed;
    top: 14px;
    right: 14px;
    z-index: 4000;
    display: flex;
    flex-direction: column;
    gap: 8px;
    max-width: min(410px, calc(100vw - 28px));
    pointer-events: none;
}

.toast-card {
    pointer-events: auto;
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 10px;
    padding: 10px 12px;
    border-radius: 8px;
    background: rgba(15, 23, 42, 0.96);
    border: 1px solid rgba(148, 163, 184, 0.35);
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.65);
    color: #f1f5f9;
    font-size: 0.8rem;
    line-height: 1.38;
    transition: transform 0.14s ease, box-shadow 0.14s ease;
}

.toast-card:hover {
    box-shadow: 0 10px 28px rgba(0, 0, 0, 0.8);
}

.toast-card.is-error {
    background: rgba(34, 12, 18, 0.97);
    border-color: rgba(239, 68, 68, 0.65);
    color: #fecaca;
}

.toast-card.is-info {
    background: rgba(12, 26, 44, 0.96);
    border-color: rgba(56, 189, 248, 0.55);
    color: #e0f2fe;
}

.toast-content {
    flex: 1;
    min-width: 0;
}

.toast-title {
    font-weight: 700;
    font-size: 0.78rem;
    margin-bottom: 2px;
    color: #ffffff;
}

.toast-card.is-error .toast-title {
    color: #fca5a5;
}

.toast-message {
    word-break: break-word;
}

.toast-close-btn {
    flex-shrink: 0;
    width: 22px;
    height: 22px;
    padding: 0;
    margin: 0;
    border-radius: 5px;
    border: 1px solid transparent;
    background: transparent;
    color: inherit;
    font-size: 0.85rem;
    line-height: 1;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    opacity: 0.82;
}

.toast-close-btn:hover {
    opacity: 1;
    background: rgba(255, 255, 255, 0.12);
}
</style>
