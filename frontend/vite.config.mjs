import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

const host = '127.0.0.1';
const proxy = { '/api': process.env.ROADVISION_API_TARGET || 'http://127.0.0.1:8000' };

export default defineConfig({
  plugins: [react()],
  server: { host, proxy, strictPort: true },
  preview: { host, proxy, strictPort: true },
});
