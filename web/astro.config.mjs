// @ts-check
import { defineConfig } from 'astro/config';

import react from '@astrojs/react';
import tailwindcss from '@tailwindcss/vite';

const BACKEND = 'http://127.0.0.1:8787';

export default defineConfig({
  integrations: [react()],

  server: {
    port: 4321,
    host: '127.0.0.1',
  },

  vite: {
    // @ts-expect-error — rollup/rolldown plugin type mismatch is benign at runtime
    plugins: [tailwindcss()],
    server: {
      proxy: {
        '/api': BACKEND,
      },
    },
  },
});
