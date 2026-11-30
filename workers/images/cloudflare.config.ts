/**
 * Configuration of the higgs-images Worker (read by the `cf` CLI: `cf dev`, `cf deploy`).
 *
 * The Worker stores product photos in R2 and serves resized WebP/AVIF copies made by the
 * Cloudflare Images binding (src/index.ts). It lets the hosted ARI page (Render) show
 * thumbnails without data/thumbs/, which is local only.
 *
 * Pipeline position: scrape -> [catalog: `higgs push-images` uploads here] -> web page.
 */
import { bindings, defineConfig } from "cf/config";
import * as entrypoint from "./src/index.ts" with { type: "cf-worker" };

export default defineConfig({
	worker: {
		name: "higgs-images",
		compatibilityDate: "2026-11-23",
		entrypoint,
		// Workers Cache: repeat requests for a resized image are answered from Cloudflare's
		// cache without running the Worker (the Images docs recommend it for the binding).
		cache: { enabled: true },
		env: {
			// The R2 bucket: originals under o/<key>, resized copies under t/<key>/<w>.<fmt>.
			// Created once with `cf r2 buckets create --name higgs-images` (see README.md).
			BUCKET: bindings.r2({ name: "higgs-images" }),
			// Cloudflare Images, used through the Worker binding (resize + re-encode bytes).
			IMAGES: bindings.images(),
			// Bearer token that `higgs push-images` sends to upload or delete; set with
			// `npx wrangler secret put UPLOAD_TOKEN --name higgs-images` (never in code).
			UPLOAD_TOKEN: bindings.secret(),
		},
	},
});
