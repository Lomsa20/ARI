# higgs-images

The product photo service for ARI (the Higgs web page). It stores each photo once in
**R2** and serves resized **WebP/AVIF** copies made by the **Cloudflare Images** binding.
The hosted page on Render has no `data/thumbs/`, so this is where its thumbnails come from.

```
higgs thumbs -> higgs push-images --PUT /o/<key>--> Worker --> R2  o/<key>          (original)
                                                      |
ARI page <img src=".../img/<key>/160.webp"> ------> Worker --> R2  t/<key>/160.webp (made once
                                                      \-> Images binding (resize)     by Images)
```

| Route | Who | What |
|---|---|---|
| `PUT /o/<key>` | `higgs push-images` (Bearer `UPLOAD_TOKEN`) | Store an original. Checked: at most 8 MB and 12,000 px, JPEG/PNG/GIF/WebP/AVIF (no SVG). Older resized copies are deleted |
| `DELETE /o/<key>` | Bearer `UPLOAD_TOKEN` | Delete an original and its copies |
| `GET /img/<key>/<w>.<fmt>` | anyone | `w` = 160, 320 or 640; `fmt` = webp or avif. Never enlarges a photo |
| `GET /health` | anyone | `ok` |

`<key>` = `catalog/images.image_key(url)`: 16 hex characters of the SHA-1 of the photo's URL.

**Cost limits:** only 3 widths x 2 formats exist, so each photo has at most 6 billable
transformations ever. Each copy is saved to R2 and served from there afterwards, and
Workers Cache plus `Cache-Control: max-age=604800` answer most requests before the Worker runs.

## Run and test locally (no account needed)

```sh
cd workers/images
npm install
npm test          # Miniflare: local R2 + the offline Images binding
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
