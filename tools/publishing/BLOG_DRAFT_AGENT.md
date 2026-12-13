# Scheduled Tuesday Draft Agent

Follow this procedure exactly. The target date is the coming Tuesday in
`America/Denver`.

## 1. Pre-flight

Run:

```bash
python3 /Users/apollo/.openclaw/workspace/apollo-intelligence/scripts/model_preflight.py --apply
```

Stop on `ok: false`. Preserve its `discordSummary` for the manifest's
`runtimeSummary`.

Read:

- `blog/BLOG_PROCESS.md`
- `blog/DRAFT_PIPELINE.md`
- `blog/CONTENT_CALENDAR.md`
- `blog/PUBLISH_QUEUE.json`
- `/Users/apollo/.openclaw/workspace/apollo-intelligence/AFFILIATE_LINKS.md`

## 2. Resume Before Creating

Inspect the queue for the target publish date and run:

```bash
python3 tools/publishing/draft_pipeline.py pending --publish-date YYYY-MM-DD
```

- `pending_review` or `approved`: the target already exists; stop.
- `awaiting_image` or `ready_for_notification`: do not select another topic.
  - If `imageReady` is true, stop and let the finalizer run.
  - If no image exists, read the manifest and call `image_generate` once using
    its saved prompt and `<slug>-hero` filename. Use `outputFormat: webp`,
    `aspectRatio: 16:9`, and `quality: high`, then end the turn.
- Never create a second slug for the same publish date.

## 3. Create a New Draft

Only when the target date has no active queue entry:

1. Audit the calendar, queue, live posts, drafts, and approved posts for
   duplicates. If the calendar is exhausted, use current primary-source news,
   SEO opportunities, and topical gaps.
2. Research current claims using primary sources wherever possible.
3. Read a recent live post to preserve the exact site shell.
4. Write a complete 1,200–1,500-word HTML draft to
   `blog/drafts/<slug>.html` with:
   - title, meta description ≤160 characters, OG tags, Article schema, and the
     target publish date;
   - `data-category` on `article.article-body`;
   - at least two contextual internal blog links;
   - no more than two relevant live affiliate links;
   - the strategy-call CTA;
   - `<!-- HERO_IMAGE_PLACEHOLDER -->` immediately before the first major h2;
   - `og:image` already set to
     `https://apolloagent.ai/images/blog/<slug>-hero.webp`.
5. Fact-check every model/product name, statistic, price, feature, and date.
6. Write `blog/image_jobs/<slug>.json` with these fields:
   - `slug`, `title`, `publishDate`, `category`, `draftPath`
   - `imagePrompt`, `imageAlt`, `imageCaption`
   - `factCheckSummary`, `topicSelection`, `runtimeSummary`
7. Stage it atomically:

   ```bash
   python3 tools/publishing/draft_pipeline.py stage blog/image_jobs/<slug>.json
   ```

   Do not continue if staging fails.
8. Call `image_generate` exactly once using the `imageRequest` returned by
   `stage`.
9. End the turn with a progress statement only. The separate finalizer owns
   image installation, queue promotion, acceptance checks, and Discord review
   notification.

Do not use shell/CLI commands to send Discord messages. Do not git push.
