import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  // Asset base path. "/" suits a domain root or a reverse proxy; set
  // VITE_BASE=/repo-name/ when the site is served from a project page.
  base: process.env.VITE_BASE ?? '/',
  build: {
    outDir: 'dist',
  },
  server: {
    // Forward API calls to a local backend so the dashboard works on the
    // same origin during development. Override with VITE_DEV_API.
    // The pattern matches "/api" and "/api/..." but not "/api-data.json",
    // the static data file the dashboard falls back to.
    proxy: {
      '^/api(/|$)': process.env.VITE_DEV_API ?? 'http://127.0.0.1:8000',
    },
  },
  test: {
    environment: 'node',
  },
});
