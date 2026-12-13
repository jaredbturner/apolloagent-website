# Durable Blog Draft Pipeline

_Last updated: December 12, 2026_

The automated draft workflow is split across two independent turns because
`image_generate` completes asynchronously. The image-completion continuation is
not trusted to retain shell or file-write tools.

## Stage 1 — Draft and Request Image

The scheduled publisher turn must complete these steps **before** calling
`image_generate`:

1. Write the complete HTML draft with `<!-- HERO_IMAGE_PLACEHOLDER -->` before
   the first major `<h2>`.
2. Write `blog/image_jobs/<slug>.json` with the article metadata, image prompt,
   alt text, caption, and fact-check summary.
3. Run:

   ```bash
   python3 tools/publishing/draft_pipeline.py stage blog/image_jobs/<slug>.json
   ```

   `stage` validates the HTML and metadata, then creates or updates the queue
   entry with `status: "awaiting_image"`.
4. Call `image_generate` once with:
   - filename: `<slug>-hero`
   - output format: `webp`
   - aspect ratio: `16:9`
5. End the turn. Do not claim the draft is ready for review yet.

Retries must inspect the target-date queue entry first. They resume an
`awaiting_image` entry and never select a second topic for the same date.

## Stage 2 — Finalize and Notify

A separate isolated finalizer turn runs after each draft attempt:

1. Discover pending work:

   ```bash
   python3 tools/publishing/draft_pipeline.py pending
   ```

2. For every pending slug whose generated media exists, run:

   ```bash
   python3 tools/publishing/draft_pipeline.py finalize <slug>
   ```

   This copies or converts the generated image, inserts the `<figure>`, checks
   the draft, and prints the exact Discord review message as JSON.
3. Send that message with the OpenClaw `message` tool and capture its message ID.
4. Record the receipt:

   ```bash
   python3 tools/publishing/draft_pipeline.py acknowledge <slug> <message-id>
   ```

5. Prove completion:

   ```bash
   python3 tools/publishing/draft_pipeline.py verify <slug>
   ```

Only `verify` success counts as a successful draft run. It requires:

- complete HTML draft;
- optimized WebP hero image;
- queue status `pending_review`;
- durable Discord message receipt.

A missing artifact or receipt is a failure, not progress and not success.
