# Hosting the ingest server — checked 26 Dec 2026, official pages

Server needs: one small container, persistent SQLite file, HTTPS, wake on
request is acceptable (CI ingest can retry), $0 until revenue.

| Option | Free offer (official) | SQLite persistence | Verdict |
|---|---|---|---|
| **Railway Free** | $5 usage/mo, no card, 1 vCPU/0.5 GB, sleeps 5–10 min idle, wakes on request ([pricing](https://railway.com/pricing), [free plan](https://docs.railway.com/pricing/free-plan)) | 0.5 GB volume included | **Best now.** No card, persistent volume, Dockerfile + `railway.json` ready. Watch: $5 exhausts → stops till next cycle; no custom domain on Free. |
| Fly.io Free | $5 usage/mo **with card** ($1/7 days without), ≤3 Machines, ≤5 GB volumes ([pricing](https://docs.fly.io/about/pricing)) | Volume $0.15/GB/mo, snapshots first 10 GB free | Best reliability: smallest Machine $2.19/mo + 1 GB volume $0.15 fits in credit, can stay always-on. Blocked on founder card. `fly.toml` ready. |
| Render Free | 750 instance hrs/mo, spins down after 15 min idle, ~1 min wake ([docs](https://render.com/docs/free)) | **None** — free services cannot attach persistent disks; local SQLite lost on spin-down/redeploy | Demo only. `render.yaml` included with that warning. Paid fix: $7/mo instance + disk $0.25/GB/mo. |
| Cloudflare Workers + D1 | 100k req/day, 10 ms CPU/req, 128 MB ([limits](https://developers.cloudflare.com/workers/platform/limits/)); D1 free 5M rows read/day, 100k written/day, 5 GB ([pricing](https://developers.cloudflare.com/d1/platform/pricing)) | D1 is hosted SQLite, durable | Best long-term scale/cost, but a JS/TS rewrite of `server.py` (est. 1–2 days incl. tests) and 10 ms CPU cap risks report aggregation; paid tier $5/mo removes it. Do after first paying teams, not before. |
| GitHub Pages | Free static hosting | No server, no DB | Landing/guides only (already live). Cannot ingest. |

## Founder signup step (Railway, ~5 min, no card)
1. railway.com → Login with GitHub (gunraj20010) → accept.
2. New Project → Deploy from GitHub repo → `gunraj20010/flakeledger`.
3. Service → Variables: set `FLAKELEDGER_API_KEY` to a long random value;
   `FLAKELEDGER_DB=/data/flakeledger.db`, `HOST=0.0.0.0` (PORT is injected).
4. Service → Volumes → add volume mounted at `/data`.
5. Settings → Networking → Generate Domain; send Muse the URL + confirm
   the API key is set (do not paste the key in chat).

Then Muse verifies `/health`, runs an ingest smoke test with synthetic
data, and wires the Action's opt-in upload docs to the real endpoint.
