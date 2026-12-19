import { fileURLToPath } from 'node:url'
import base from '../frontend/vite.config.js'

// Same production Vue/Vite config, different local ports for isolated tests.
export default {
  ...base,
  root: fileURLToPath(new URL('../frontend/', import.meta.url)),
  server: {
    ...base.server, port: 5175, strictPort: true,
    proxy: Object.fromEntries(['/api', '/health'].map((path) => [path, {
      target: 'http://127.0.0.1:8101', changeOrigin: true,
    }])),
  },
}
