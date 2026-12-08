<script setup>
// Card with a clickable header that shows/hides its body. The body stays mounted
// (v-show) so typed-in form values survive collapsing.
defineProps({
    title: { type: String, required: true },
    open: { type: Boolean, default: true }
});

const emit = defineEmits(['update:open']);
</script>

<template>
    <section class="collapsible-section" :class="{ collapsed: !open }">
        <h4 class="collapsible-heading">
            <button
                type="button"
                class="collapsible-head"
                :aria-expanded="open"
                @click="emit('update:open', !open)"
            >
                <span class="collapsible-chevron" aria-hidden="true">{{ open ? '▾' : '▸' }}</span>
                <span class="collapsible-title">{{ title }}</span>
                <span class="collapsible-badge">
                    <slot name="badge" />
                </span>
            </button>
        </h4>
        <div v-show="open" class="collapsible-body">
            <slot />
        </div>
    </section>
</template>

<style scoped>
/* Matches the left drawer's .section-card look */
.collapsible-section {
    background: #1f2937;
    border: 1px solid #374151;
    border-radius: 6px;
    box-shadow: 0 2px 6px rgba(0, 0, 0, 0.2);
    transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.collapsible-section:hover {
    border-color: #4b5563;
    box-shadow: 0 4px 12px rgba(0, 0, 0, 0.35);
}

.collapsible-heading {
    margin: 0;
    font-size: inherit;
}

.collapsible-head {
    width: 100%;
    display: flex;
    align-items: center;
    gap: 7px;
    padding: 9px 12px;
    margin: 0;
    border: none;
    border-radius: 6px;
    background: transparent;
    color: inherit;
    text-align: left;
    cursor: pointer;
}

.collapsible-head:hover {
    background: rgba(55, 65, 81, 0.35);
}

.collapsible-head:focus-visible {
    outline: 2px solid #2dd4bf;
    outline-offset: -2px;
}

.collapsible-chevron {
    width: 10px;
    color: #9ca3af;
    font-size: 0.75rem;
}

.collapsible-title {
    font-size: 0.8rem;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: #9ca3af;
    white-space: nowrap;
}

.collapsible-badge {
    margin-left: auto;
    min-width: 0;
    display: flex;
    align-items: center;
    gap: 6px;
    overflow: hidden;
}

.collapsible-body {
    padding: 0 12px 10px;
    display: flex;
    flex-direction: column;
    gap: 8px;
}
</style>
