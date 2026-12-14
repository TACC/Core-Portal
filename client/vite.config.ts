import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import { defineConfig } from 'vitest/config';

const certDir = resolve(
  import.meta.dirname,
  '../server/conf/nginx/certificates'
);
let sslKey, sslCert;
try {
  sslKey = readFileSync(resolve(certDir, 'cep.test.key'));
  sslCert = readFileSync(resolve(certDir, 'cep.test.crt'));
} catch {
  // in e.g. CI settings these key values are unused and unneeded.
}

export default defineConfig({
  base: '/core/static/',

  css: {
    preprocessorOptions: {
      scss: {
        charset: false,
      },
    },
  },

  plugins: [react(), tailwindcss()],

  resolve: {
    alias: {
      _common: resolve(import.meta.dirname, 'src/components/_common'),
      _custom: resolve(import.meta.dirname, 'src/components/_custom'),
      hooks: resolve(import.meta.dirname, 'src/hooks'),
      utils: resolve(import.meta.dirname, 'src/utils'),
      styles: resolve(import.meta.dirname, 'src/styles'),
    },
  },

  server: {
    origin: 'https://cep.test',
    port: 3000,
    host: '127.0.0.1',
    https: {
      key: sslKey,
      cert: sslCert,
    },
    cors: {
      origin: ['https://cep.test'],
    },
    hmr: {
      protocol: 'wss',
      host: 'cep.test',
      port: 3000,
    },
  },

  test: {
    globals: true,
    environment: 'jsdom',
    testTimeout: 10_000,
    maxWorkers: '50%', // Prevents local test flake due to resource contention
    setupFiles: ['./vitest.setup.ts'],
    coverage: {
      exclude: [
        'packages/core-components/components/ui/**/*.{ts,tsx,js,jsx}',
        'packages/core-components/hooks/**/*.{ts,tsx,js,jsx}',
        'packages/core-components/lib/**/*.{ts,tsx,js,jsx}',
        'packages/test-fixtures/**/*.{ts,tsx,js,jsx}',
        'src/components/UIPatterns/**/*.{ts,tsx,js,jsx}',
      ],
    },
    globalSetup: ['./vitest.globals.ts'],
  },
});
