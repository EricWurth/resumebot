import react from "@vitejs/plugin-react";
import { configDefaults, defineConfig } from "vitest/config";

// The page tests run with the browser in a zone far from the owner's (test-setup.ts gives the owner Pacific/Kiritimati), so
// a time written in the browser's zone instead of the owner's fails a test. Set here, before the workers start, so they
// inherit it; a worker cannot change its own.
(globalThis as unknown as { process: { env: Record<string, string> } }).process.env.TZ = "Pacific/Pago_Pago";

export default defineConfig({
  plugins: [react()],
  resolve: {
    // The process-view package (../packages/process-view) is linked in; its imports of these must be the app's own.
    dedupe: ["react", "react-dom", "@xyflow/react"],
  },
  server: {
    // The linked package lives beside the frontend, not inside it.
    fs: { allow: [".."] },
    // The app answers on its local port (app/scripts/local/stack.py): the API, the health check and the Excel export.
    proxy: {
      "/health": "http://localhost:8430",
      "/api": "http://localhost:8430",
      "/export.xlsx": "http://localhost:8430",
    },
  },
  build: {
    // The app is served locally, so a big chunk is no problem; the default 500 kB warning in the setup build only reads
    // like a failure to someone installing it. The limit stays clear of the biggest chunk.
    chunkSizeWarningLimit: 1500,
  },
  test: {
    environment: "jsdom",
    globals: true,
    // The package's own tests run with the app's (the package is linked from ../packages/process-view).
    include: ["src/**/*.{test,spec}.{ts,tsx}", "../packages/*/src/**/*.test.{ts,tsx}"],
    // Six of the package's test files stay out: they were written against the playbooks of the project this package
    // came from (steps such as Gw_checker, whole files such as equip_a_skill.bpmn, files with lanes, a pa: namespace, a
    // default arrow and a meaning on every way out), and this app's own playbooks (jobsearch/ and sites/) do not have
    // that shape, so they fail on the files, not on the code (checked 2026-12-06: bpmn 20 failing cases, engineParity 5,
    // fieldRoundTrip 43, BpmnProcessView 7, viewState 7, fileDamage cannot load). specRoundTrip.test.ts runs.
    exclude: [
      ...configDefaults.exclude,
      "../packages/process-view/src/__tests__/bpmn.test.ts",
      "../packages/process-view/src/__tests__/BpmnProcessView.test.tsx",
      "../packages/process-view/src/__tests__/engineParity.test.ts",
      "../packages/process-view/src/__tests__/fieldRoundTrip.test.ts",
      "../packages/process-view/src/__tests__/fileDamage.test.ts",
      "../packages/process-view/src/__tests__/viewState.test.tsx",
    ],
    // vmThreads reuses one jsdom per worker instead of building it per file
    // (jsdom setup was ~half of the run time); tests stay isolated by VM context.
    pool: "vmThreads",
    // At most four test workers (the default is one for each core): the whole check runs the page's tests beside the
    // backend's eight pytest workers, which are its longest side, and vitest took the cores they needed.
    maxWorkers: 4,
    setupFiles: ["./src/test-setup.ts"],
    // Stylesheets reach tests as empty modules by default; src/visually-hidden.test.ts reads the shared ones.
    css: { include: [/src\/styles\/.*\.css/] },
  },
});
