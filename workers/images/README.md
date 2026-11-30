# higgs-images

The product photo service for ARI (the Higgs web page). The laptop's finished thumbnails
(160 and 320 px WebP, made by `higgs thumbs`) are uploaded to **R2**, and the Worker serves
them to the hosted page on Render, which has no `data/thumbs/`.

```
higgs thumbs -> higgs push-images --PUT /t/<key>/<w>.webp--> Worker --> R2  t/<key>/160.webp
                                                                             t/<key>/320.webp
ARI page <img src=".../img/<key>/160.webp"> ---------------> Worker --> R2  (served as stored)
```

| Route | Who | What |
|---|---|---|
| `PUT /t/<key>/<w>.webp` | `higgs push-images` (Bearer `UPLOAD_TOKEN`) | Store a ready thumbnail: `w` = 160 or 320, a real WebP file, at most 512 KB |
| `GET /img/<key>/<w>.webp` | anyone | The stored thumbnail (404 if none) |
| `PUT /o/<key>`, `DELETE /o/<key>` | Bearer `UPLOAD_TOKEN` | Originals, resized here by Cloudflare Images (not used by `push-images`; see below) |
| `GET /health` | anyone | `ok` |

`<key>` = `catalog/images.image_key(url)`: 16 hex characters of the SHA-1 of the photo's URL.

## Staying on the free plan (checked 2026-11-30)

| Free limit | ARI's use |
|---|---|
| Cloudflare Images: 5,000 unique resizes / month | **0**: thumbnails are made on the laptop; without an original nothing can be resized |
| R2 storage: 10 GB | ~430 MB (38,296 photos x 2 sizes); `push-images` stops at 5 GB (`CLOUD_BUDGET_BYTES`) |
| R2 writes (Class A): 1 million / month | ~77,000 the first time, then only new photos |
| R2 reads (Class B): 10 million / month | one per photo view that isn't cached |
| Workers: 100,000 requests / day | one per photo shown; `Cache-Control: max-age=604800` and Workers Cache answer repeats |

On the free plan nothing is ever billed: past a limit, requests fail (the page then shows
the category icon), they are not charged.

## Run and test locally (no account needed)

```sh
cd workers/images
npm install
npm test          # Miniflare: a local R2 bucket, no network
npm run typecheck
npx cf dev        # http://localhost:5173 ; put UPLOAD_TOKEN=... in .dev.vars for uploads
```

## Deploy (once)

```sh
cf auth login                                   # cf keeps its own login
cf r2 buckets create --name higgs-images
cf deploy                                       # prints the workers.dev address
npx wrangler secret put UPLOAD_TOKEN --name higgs-images   # a long random string
```

Then, in the project's `.env` (and `IMAGES_BASE_URL` also on Render):

```
IMAGES_BASE_URL=https://higgs-images.<your-subdomain>.workers.dev
IMAGES_UPLOAD_TOKEN=<the same string as UPLOAD_TOKEN>
```

`higgs push-images` uploads every thumbnailed photo (resumable; nightly after `higgs thumbs`),
then `higgs seed` so Render's catalog knows which photos are uploaded (`images.cloud_at`).
