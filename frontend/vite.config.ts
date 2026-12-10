import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'

// Records which browser sign-in the bundle was built with, so the server's
// readiness check can refuse a build that would fall back to demo sign-in
// or point at a different Supabase project. Only public values are written.
function buildConfigManifest(): Plugin {
  let env: Record<string, string | undefined> = {}
  return {
    name: 'explainora-build-config',
    apply: 'build',
    configResolved(config) {
      // The same VITE_ values (env files and process environment) the bundle embeds.
      env = config.env
    },
    generateBundle() {
      const supabaseUrl = env.VITE_SUPABASE_URL?.trim() || null
      const publishableKey = env.VITE_SUPABASE_PUBLISHABLE_KEY?.trim()
      this.emitFile({
        type: 'asset',
        fileName: 'build-config.json',
        source: `${JSON.stringify({ supabaseAuth: Boolean(supabaseUrl && publishableKey), supabaseUrl }, null, 2)}\n`,
      })
    },
  }
}

export default defineConfig({
  base: '/',
  plugins: [react(), buildConfigManifest()],
  server: {
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:5000',
        changeOrigin: true,
      },
      '/socket.io': {
        target: 'http://127.0.0.1:5000',
        changeOrigin: true,
        ws: true,
      },
      '/media': {
        target: 'http://127.0.0.1:5000',
        changeOrigin: true,
      },
      '/segments': {
        target: 'http://127.0.0.1:5000',
        changeOrigin: true,
      },
      '/outputs': {
        target: 'http://127.0.0.1:5000',
        changeOrigin: true,
      },
      '/stream': {
        target: 'http://127.0.0.1:5000',
        changeOrigin: true,
      },
      '/generate': {
        target: 'http://127.0.0.1:5000',
        changeOrigin: true,
      },
    },
  },
})
