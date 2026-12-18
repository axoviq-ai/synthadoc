// Copyright (C) 2026 William Johnason / axoviq.com
import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  base: "/app/",
  // The year of this build, for the copyright line; not the visitor's clock.
  define: { __BUILD_YEAR__: JSON.stringify(new Date().getFullYear()) },
  build: {
    outDir: "dist",
  },
  test: {
    environment: "node",
  },
})
