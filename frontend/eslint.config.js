import js from '@eslint/js';
import pluginVue from 'eslint-plugin-vue';
import globals from 'globals';

export default [
    { ignores: ['dist/**', 'node_modules/**', 'public/**'] },
    js.configs.recommended,
    ...pluginVue.configs['flat/essential'],
    {
        files: ['**/*.{js,vue}'],
        languageOptions: {
            ecmaVersion: 'latest',
            sourceType: 'module',
            globals: { ...globals.browser }
        },
        rules: {
            'no-unused-vars': ['warn', { argsIgnorePattern: '^_', varsIgnorePattern: '^_', caughtErrors: 'none' }],
            'no-empty': ['warn', { allowEmptyCatch: true }],
            'vue/multi-word-component-names': 'off',
            // Catalog objects are shared reactive records patched in place by design
            // (Framing/ObjectList); flag new occurrences without failing the lint run.
            'vue/no-mutating-props': 'warn'
        }
    },
    {
        files: ['vite.config.js', 'eslint.config.js', 'tests/**/*.js'],
        languageOptions: { globals: { ...globals.node } }
    }
];
