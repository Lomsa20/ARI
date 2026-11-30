/**
 * Tests for the higgs-images Worker (src/index.ts): uploads are authorized and checked,
 * resized copies are made by the Images binding and kept in R2, and addresses outside the
 * fixed widths/formats never reach Images. Runs in Miniflare (vitest.config.ts): local
 * R2 and the offline Images binding, no network.
 */
import { env, SELF } from "cloudflare:test";
import { expect, it } from "vite-plus/test";

// A real 400 x 200 PNG (1-bit, white), small enough to inline.
const PNG_400x200 = Uint8Array.from(
	atob(
		"iVBORw0KGgoAAAANSUhEUgAAAZAAAADIAQAAAADubopPAAAAOklEQVR42u3LoQEAAAgDoOn/P+sNBht0anLVURRFURRFURRFURRFURRFURRFURRFURRFURRFURTlpSz72wKPhH4BuAAAAABJRU5ErkJggg==",
	),
	(c) => c.charCodeAt(0),
);
const KEY = "0123456789abcdef"; // a valid 16-hex-character image key
const AUTH = { Authorization: "Bearer test-token" };

/** PUT bytes as original `key`, with the test token unless `headers` replaces it. */
function put(key: string, body: BodyInit, headers: HeadersInit = AUTH): Promise<Response> {
	return SELF.fetch(`https://images.test/o/${key}`, { method: "PUT", body, headers });
}

it("refuses uploads without the right token", async () => {
	// The upload endpoint must not be open: anyone could fill the bucket or replace photos.
	expect((await put(KEY, PNG_400x200, {})).status).toBe(401);
	expect((await put(KEY, PNG_400x200, { Authorization: "Bearer wrong" })).status).toBe(401);
	expect(await env.BUCKET.head(`o/${KEY}`)).toBeNull();
});

it("refuses bad keys and files that are not images", async () => {
	// Keys are image_key() hashes only (no paths), and only real images are stored.
	expect((await put("../etc/passwd", PNG_400x200)).status).toBe(404); // not a 2-part path
	expect((await put("NOT-HEX-KEY-0000", PNG_400x200)).status).toBe(400);
	expect((await put(KEY, "<html>not an image</html>")).status).toBe(415);
	const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>';
	expect((await put(KEY, svg)).status).toBe(415); // SVG can carry scripts
});

it("stores an upload and serves resized WebP and AVIF copies", async () => {
	// The main path: upload once, then the page asks for 160 px cards.
	const uploaded = await put(KEY, PNG_400x200);
	expect(uploaded.status).toBe(201);
	expect(await uploaded.json()).toMatchObject({ key: KEY, width: 400, height: 200 });

	for (const [ext, type] of [
		["webp", "image/webp"],
		["avif", "image/avif"],
	]) {
		const response = await SELF.fetch(`https://images.test/img/${KEY}/160.${ext}`);
		expect(response.status).toBe(200);
		expect(response.headers.get("Content-Type")).toBe(type);
		expect(response.headers.get("Cache-Control")).toContain("max-age=");
		// The copy keeps the aspect ratio: 400 x 200 -> 160 x 80.
		const info = await env.IMAGES.info(response.body!);
		expect(info).toMatchObject({ width: 160, height: 80 });
	}
});

it("keeps each resized copy in R2 so it is made only once", async () => {
	// Images bills each unique transformation: a second request must come from R2.
	await put(KEY, PNG_400x200);
	await (await SELF.fetch(`https://images.test/img/${KEY}/320.webp`)).arrayBuffer();
	// waitUntil saves the copy after the reply; poll briefly for it.
	let stored = null;
	for (let i = 0; i < 20 && !stored; i++) {
		stored = await env.BUCKET.head(`t/${KEY}/320.webp`);
		if (!stored) await new Promise((r) => setTimeout(r, 25));
	}
	expect(stored?.httpMetadata?.contentType).toBe("image/webp");
	// A new upload of the same key drops the old copies, so they are remade from it.
	await put(KEY, PNG_400x200);
	expect(await env.BUCKET.head(`t/${KEY}/320.webp`)).toBeNull();
});

it("never transforms for widths or formats outside the fixed lists", async () => {
	// Otherwise a visitor could request endless unique sizes, each billed by Images.
	await put(KEY, PNG_400x200);
	for (const path of [`${KEY}/161.webp`, `${KEY}/160.png`, `${KEY}/160.webp.x`, `zz/160.webp`]) {
		expect((await SELF.fetch(`https://images.test/img/${path}`)).status).toBe(404);
	}
	expect((await SELF.fetch(`https://images.test/img/fedcba9876543210/160.webp`)).status).toBe(404);
});

it("never enlarges a small original", async () => {
	// scale-down: a 400 px photo asked for at 640 px stays 400 px wide (as PIL thumbnail()).
	await put(KEY, PNG_400x200);
	const response = await SELF.fetch(`https://images.test/img/${KEY}/640.webp`);
	expect(await env.IMAGES.info(response.body!)).toMatchObject({ width: 400, height: 200 });
});

it("deletes an original with its copies", async () => {
	// For cleanup: a photo no product uses any more can be removed with its copies.
	await put(KEY, PNG_400x200);
	await (await SELF.fetch(`https://images.test/img/${KEY}/160.webp`)).arrayBuffer();
	const deleted = await SELF.fetch(`https://images.test/o/${KEY}`, {
		method: "DELETE",
		headers: AUTH,
	});
	expect(deleted.status).toBe(204);
	expect(await env.BUCKET.head(`o/${KEY}`)).toBeNull();
	expect((await SELF.fetch(`https://images.test/img/${KEY}/160.webp`)).status).toBe(404);
});

// A minimal valid WebP header ("RIFF" + size + "WEBP" + a VP8L chunk start): enough for
// the upload check, which reads only the first 12 bytes.
const WEBP = new Uint8Array([
	0x52, 0x49, 0x46, 0x46, 0x1a, 0, 0, 0, 0x57, 0x45, 0x42, 0x50, 0x56, 0x50, 0x38, 0x4c, 0x0d, 0, 0,
	0, 0x2f, 0, 0, 0, 0x10, 0x07, 0x10, 0x11, 0x11, 0x88, 0x88, 0xfe, 0x07, 0,
]);

/** PUT a ready thumbnail as t/<key>/<file>. */
function putThumb(key: string, file: string, body: BodyInit, headers: HeadersInit = AUTH) {
	return SELF.fetch(`https://images.test/t/${key}/${file}`, { method: "PUT", body, headers });
}

it("stores ready thumbnails and serves them without resizing", async () => {
	// The free plan's 5,000 resizes a month can't cover ~38,000 photos: the laptop's
	// thumbnails are uploaded as they are and served straight from R2 (no original).
	expect((await putThumb(KEY, "160.webp", WEBP)).status).toBe(201);
	const served = await SELF.fetch(`https://images.test/img/${KEY}/160.webp`);
	expect(served.status).toBe(200);
	expect(served.headers.get("Content-Type")).toBe("image/webp");
	expect(new Uint8Array(await served.arrayBuffer())).toEqual(WEBP);
	// Without an original nothing can be resized: another size is a 404, not a resize.
	expect((await SELF.fetch(`https://images.test/img/${KEY}/640.webp`)).status).toBe(404);
});

it("checks thumbnail uploads: token, key, width and WebP bytes", async () => {
	// The same protection as originals: no token, no write; only our sizes and real WebP.
	const OTHER = "00112233445566ff"; // a key no other test stores (R2 persists across tests)
	expect((await putThumb(OTHER, "160.webp", WEBP, {})).status).toBe(401);
	expect((await putThumb("NOT-HEX-KEY-0000", "160.webp", WEBP)).status).toBe(400);
	expect((await putThumb(OTHER, "161.webp", WEBP)).status).toBe(400);
	expect((await putThumb(OTHER, "160.webp", PNG_400x200)).status).toBe(415);
	expect((await putThumb(OTHER, "160.webp", new Uint8Array(600_000))).status).toBe(413);
	expect(await env.BUCKET.head(`t/${OTHER}/160.webp`)).toBeNull();
});
