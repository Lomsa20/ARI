/**
 * higgs-images: the product photo service for ARI, the Higgs shopping agent's web page.
 *
 * Stores each product photo once in R2 and serves resized copies made by the Cloudflare
 * Images binding, so the hosted page (Render, which has no data/thumbs/) shows the same
 * small, fast pictures as the laptop.
 *
 *   PUT    /t/<key>/<w>.webp    upload a ready thumbnail (Bearer UPLOAD_TOKEN); what
 *                               `higgs push-images` sends since 2026-11-30 (below)
 *   PUT    /o/<key>             upload an original (Bearer UPLOAD_TOKEN), resized here
 *   DELETE /o/<key>             delete an original and its resized copies (Bearer token)
 *   GET    /img/<key>/<w>.<fmt> a resized copy: w in WIDTHS, fmt webp or avif (public)
 *   GET    /health              "ok" (for a quick check after a deploy)
 *
 * <key> is catalog/images.image_key(url) on the Python side: 16 hex characters of the
 * SHA-1 of the photo's original URL, so both sides name a photo the same way.
 *
 * Cost and abuse limits: only a few fixed widths and two formats exist, so a visitor can't
 * make us pay for endless unique transformations (each one is billed by Images); every
 * resized copy is saved back to R2, so it is made once, not once per cache miss.
 *
 * Free plan (2026-11-30): Cloudflare Images includes 5,000 unique resizes a month, and the
 * catalog has ~38,000 photos. So `higgs push-images` uploads the laptop's finished 160/320
 * px WebP thumbnails to t/<key>/<w>.webp, which GET /img serves straight from R2: no
 * resize at all. Without an original in R2 nothing can ever be resized (a 404).
 *
 * Pipeline position: scrape -> catalog (`higgs thumbs`, `higgs push-images`) -> [this
 * Worker] -> the web page's cards.
 */

// ===== Limits =====
const KEY = /^[0-9a-f]{16}$/; // the 16-hex-character image key (see the module docstring)
// Widths the page can ask for: 160 (card), 320 (card on sharp screens), 640 (a larger
// view). A fixed list caps the number of unique transformations Images bills for.
export const WIDTHS = [160, 320, 640] as const;
// Output formats by file extension. Both are what every current browser shows.
export const FORMATS = { webp: "image/webp", avif: "image/avif" } as const;
export const MAX_BYTES = 8_000_000; // the same cap as catalog/images.py MAX_BYTES
const MAX_THUMB_BYTES = 512_000; // a ready thumbnail is ~5-30 KB; anything far bigger isn't one
const MAX_SIDE = 12_000; // px: bigger "photos" are not product photos (and slow to decode)
// Formats accepted as originals. SVG is refused: it can carry scripts, and the Images
// binding doesn't rasterize it with a width/height (info() returns no size for it).
const ACCEPTED = new Set(["image/jpeg", "image/png", "image/gif", "image/webp", "image/avif"]);
const QUALITY = 80; // WebP/AVIF quality: the same as the local thumbnails (WEBP_QUALITY)

// Browsers and Cloudflare's cache keep a resized copy for a week. Not "immutable": a
// store can replace the photo behind the same URL, and the next push uploads it again.
const CACHE_IMAGE = "public, max-age=604800";
// A missing image is cached briefly, so an upload shows within minutes.
const CACHE_MISSING = "public, max-age=300";

// ===== Entry point =====
export default {
	/**
	 * Route one request. Never throws: errors become plain-text responses.
	 *
	 * Side effects: R2 reads and writes; Images binding calls (billed per unique
	 * transformation per month); ctx.waitUntil keeps saving a resized copy after the reply.
	 */
	async fetch(request, env, ctx): Promise<Response> {
		const url = new URL(request.url);
		const parts = url.pathname.split("/").filter(Boolean); // "/img/ab.../160.webp" -> 3 parts
		try {
			if (parts[0] === "img" && parts.length === 3 && ["GET", "HEAD"].includes(request.method)) {
				return await serveResized(env, ctx, parts[1], parts[2], request.method === "HEAD");
			}
			if (parts[0] === "t" && parts.length === 3) {
				if (!(await authorized(request, env))) return text("unauthorized", 401);
				if (request.method === "PUT") return await uploadThumb(request, env, parts[1], parts[2]);
				return text("method not allowed", 405);
			}
			if (parts[0] === "o" && parts.length === 2) {
				if (!(await authorized(request, env))) return text("unauthorized", 401);
				if (request.method === "PUT") return await upload(request, env, parts[1]);
				if (request.method === "DELETE") return await remove(env, parts[1]);
				return text("method not allowed", 405);
			}
			if (url.pathname === "/health") return text("ok", 200);
			return text("not found", 404);
		} catch (error) {
			// Logged for `npx wrangler tail higgs-images`; the visitor gets no details.
			console.error("higgs-images error", request.method, url.pathname, error);
			return text("error", 500);
		}
	},
} satisfies ExportedHandler<Env>;

// ===== Serving =====
/**
 * A resized copy of photo `key` at `file` ("160.webp"): from R2 when made before, else
 * made now from the original with the Images binding and saved to R2 in the background.
 *
 * Returns 404 for an unknown key, width or format, or a missing original.
 */
async function serveResized(
	env: Env,
	ctx: ExecutionContext,
	key: string,
	file: string,
	headOnly: boolean,
): Promise<Response> {
	// Step 1: check the address. Anything outside the fixed widths/formats is a 404, so it
	// can't trigger a transformation.
	const match = /^(\d+)\.(webp|avif)$/.exec(file); // "160.webp" -> 160, "webp"
	const width = match ? Number(match[1]) : 0;
	if (!KEY.test(key) || !match || !(WIDTHS as readonly number[]).includes(width)) {
		return text("not found", 404);
	}
	const format = FORMATS[match[2] as keyof typeof FORMATS];
	const resizedKey = `t/${key}/${file}`;

	// Step 2: a copy made earlier (by any visitor) is in R2: serve it, no Images call.
	const stored = await env.BUCKET.get(resizedKey);
	if (stored) return imageResponse(headOnly ? null : stored.body, format);

	// Step 3: make it from the original. scale-down keeps the aspect ratio and never
	// enlarges a small photo (the local thumbnails do the same: PIL's thumbnail()).
	const original = await env.BUCKET.get(`o/${key}`);
	if (!original) return text("not found", 404, CACHE_MISSING);
	const result = await env.IMAGES.input(original.body)
		.transform({ width, height: width, fit: "scale-down" })
		.output({ format, quality: QUALITY });
	// Read the bytes once: they go both to the visitor and to R2 (small: ~5-30 KB).
	const bytes = await new Response(result.image()).arrayBuffer();

	// Step 4: save the copy for next time without making the visitor wait for it.
	ctx.waitUntil(env.BUCKET.put(resizedKey, bytes, { httpMetadata: { contentType: format } }));
	return imageResponse(headOnly ? null : bytes, format);
}

/** An image response with the cache and safety headers. */
function imageResponse(body: BodyInit | null, contentType: string): Response {
	return new Response(body, {
		headers: {
			"Content-Type": contentType,
			"Cache-Control": CACHE_IMAGE,
			"X-Content-Type-Options": "nosniff", // the browser must not guess another type
			"Access-Control-Allow-Origin": "*", // public product photos; lets any page show them
		},
	});
}

// ===== Uploads =====
/**
 * Store the request body as original `key` after checking it is a real, accepted image.
 * Any resized copies of an older original are deleted, so they are made again.
 *
 * Returns 201 with {key, format, width, height, bytes}; 400 bad key, 411 no length,
 * 413 too large, 415 not an accepted image. Side effects: R2 writes and deletes.
 */
async function upload(request: Request, env: Env, key: string): Promise<Response> {
	if (!KEY.test(key)) return text("bad key", 400);

	// Step 1: size. Checked from the header before reading anything, then again on the
	// bytes (the header could lie).
	const declared = Number(request.headers.get("Content-Length") ?? "NaN");
	if (!Number.isFinite(declared)) return text("length required", 411);
	if (declared > MAX_BYTES) return text("too large", 413);
	const bytes = await request.arrayBuffer();
	if (bytes.byteLength > MAX_BYTES) return text("too large", 413);
	if (bytes.byteLength === 0) return text("not an image", 415);

	// Step 2: is it an image we accept? info() decodes only the header and is free
	// (not billed as a transformation); it throws for anything that isn't an image.
	let info: ImageInfoResponse;
	try {
		info = await env.IMAGES.info(new Blob([bytes]).stream());
	} catch {
		return text("not an image", 415);
	}
	if (!("width" in info) || !ACCEPTED.has(info.format)) return text("unsupported format", 415);
	if (info.width > MAX_SIDE || info.height > MAX_SIDE) return text("too large", 413);

	// Step 3: store the original, then drop resized copies of any older version.
	await env.BUCKET.put(`o/${key}`, bytes, {
		httpMetadata: { contentType: info.format },
		customMetadata: { width: String(info.width), height: String(info.height) },
	});
	await deleteResized(env, key);
	return Response.json(
		{ key, format: info.format, width: info.width, height: info.height, bytes: bytes.byteLength },
		{ status: 201 },
	);
}

/**
 * Store a ready thumbnail (made on the laptop by `higgs thumbs`) as t/<key>/<w>.webp,
 * exactly where serveResized looks first, so it is served without any resize.
 *
 * Returns 201 with {key, width, bytes}; 400 bad key or width, 411 no length, 413 too
 * large, 415 not a WebP file. Side effect: one R2 write.
 */
async function uploadThumb(
	request: Request,
	env: Env,
	key: string,
	file: string,
): Promise<Response> {
	const match = /^(\d+)\.webp$/.exec(file); // "160.webp" -> 160
	const width = match ? Number(match[1]) : 0;
	if (!KEY.test(key) || !(WIDTHS as readonly number[]).includes(width)) {
		return text("bad key or width", 400);
	}
	const declared = Number(request.headers.get("Content-Length") ?? "NaN");
	if (!Number.isFinite(declared)) return text("length required", 411);
	if (declared > MAX_THUMB_BYTES) return text("too large", 413);
	const bytes = new Uint8Array(await request.arrayBuffer());
	if (bytes.byteLength > MAX_THUMB_BYTES) return text("too large", 413);
	// A WebP file starts with "RIFF", 4 size bytes, then "WEBP". Checked by hand: the
	// Images binding's info() is free, but this route must work without it.
	const ascii = (from: number, to: number) => String.fromCharCode(...bytes.slice(from, to));
	if (bytes.byteLength < 12 || ascii(0, 4) !== "RIFF" || ascii(8, 12) !== "WEBP") {
		return text("not a WebP file", 415);
	}
	await env.BUCKET.put(`t/${key}/${width}.webp`, bytes, {
		httpMetadata: { contentType: "image/webp" },
	});
	return Response.json({ key, width, bytes: bytes.byteLength }, { status: 201 });
}

/** Delete original `key` and its resized copies. Returns 204 (also when it didn't exist). */
async function remove(env: Env, key: string): Promise<Response> {
	if (!KEY.test(key)) return text("bad key", 400);
	await env.BUCKET.delete(`o/${key}`);
	await deleteResized(env, key);
	return new Response(null, { status: 204 });
}

/** Delete every resized copy of `key` (t/<key>/...). Side effect: R2 list and delete. */
async function deleteResized(env: Env, key: string): Promise<void> {
	// At most WIDTHS x FORMATS (6) copies exist, far below one list page (1,000 keys).
	const listed = await env.BUCKET.list({ prefix: `t/${key}/` });
	if (listed.objects.length > 0) await env.BUCKET.delete(listed.objects.map((o) => o.key));
}

// ===== Helpers =====
/**
 * Whether the request carries "Authorization: Bearer <UPLOAD_TOKEN>". Compared in
 * constant time (on SHA-256 digests, which always have equal length), so response timing
 * reveals nothing about the token. No token configured = every upload refused.
 */
async function authorized(request: Request, env: Env): Promise<boolean> {
	const expected = env.UPLOAD_TOKEN;
	const given = /^Bearer (.+)$/.exec(request.headers.get("Authorization") ?? "")?.[1];
	if (!expected || !given) return false;
	const digest = async (s: string) => crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
	const [a, b] = await Promise.all([digest(given), digest(expected)]);
	return crypto.subtle.timingSafeEqual(a, b);
}

/** A plain-text response (errors and /health), optionally cacheable. */
function text(body: string, status: number, cacheControl = "no-store"): Response {
	return new Response(body, {
		status,
		headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": cacheControl },
	});
}
