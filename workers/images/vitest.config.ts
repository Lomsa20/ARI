/**
 * Test setup: runs test/*.test.ts inside the Workers runtime (Miniflare) with the real
 * cloudflare.config.ts bindings, simulated locally: R2 is an in-memory bucket and Images
 * is the offline version (resize and format only), so the tests use no network and cost
 * nothing.
 */
import { cloudflareTest } from "@cloudflare/vitest-plugin";
import { defineConfig } from "vite-plus";

export default defineConfig({
	plugins: [
		cloudflareTest({
			config: true,
			// The upload secret for the tests only; the real one is set with
			// `npx wrangler secret put UPLOAD_TOKEN --name higgs-images`.
			miniflare: { bindings: { UPLOAD_TOKEN: "test-token" } },
		}),
	],
});
