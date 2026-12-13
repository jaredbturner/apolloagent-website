#!/usr/bin/env python3
"""Durable two-stage draft/image workflow for Apollo Intelligence blog jobs."""

from __future__ import annotations

import argparse
import fcntl
import html
import json
import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

BASE_URL = "https://apolloagent.ai"
PLACEHOLDER = "<!-- HERO_IMAGE_PLACEHOLDER -->"
VALID_CATEGORIES = {
    "ai-news",
    "business-automation",
    "role-guides",
    "case-studies",
    "industry-guides",
}
REQUIRED_MANIFEST_FIELDS = (
    "slug",
    "title",
    "publishDate",
    "category",
    "draftPath",
    "imagePrompt",
    "imageAlt",
    "imageCaption",
    "factCheckSummary",
    "topicSelection",
)
PENDING_STATUSES = {"awaiting_image", "ready_for_notification"}


def root_dir() -> Path:
    override = os.environ.get("APOLLO_WEBSITE_ROOT")
    return Path(override).expanduser().resolve() if override else Path(__file__).resolve().parents[2]


def queue_path(root: Path) -> Path:
    return root / "blog/PUBLISH_QUEUE.json"


def jobs_dir(root: Path) -> Path:
    return root / "blog/image_jobs"


def media_dir() -> Path:
    override = os.environ.get("OPENCLAW_GENERATED_MEDIA_DIR")
    return Path(override).expanduser() if override else Path.home() / ".openclaw/media/tool-image-generation"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def emit(value: Any) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False))


def fail(message: str) -> None:
    emit({"ok": False, "error": message})
    raise SystemExit(1)


def read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        fail(f"File not found: {path}")
    except json.JSONDecodeError as exc:
        fail(f"Invalid JSON in {path}: {exc}")
    if not isinstance(value, dict):
        fail(f"Expected a JSON object in {path}")
    return value


def write_json_atomic(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    temp.replace(path)


@contextmanager
def pipeline_lock(root: Path) -> Iterator[None]:
    lock_path = root / "blog/.draft-pipeline.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
        fcntl.flock(handle, fcntl.LOCK_UN)


def normalize_slug(value: str) -> str:
    slug = Path(value).stem.lower()
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
        fail(f"Invalid slug: {value!r}")
    return slug


def manifest_path(root: Path, slug: str) -> Path:
    return jobs_dir(root) / f"{normalize_slug(slug)}.json"


def validate_manifest(manifest: dict[str, Any]) -> None:
    missing = [key for key in REQUIRED_MANIFEST_FIELDS if not str(manifest.get(key, "")).strip()]
    if missing:
        fail(f"Manifest is missing required fields: {', '.join(missing)}")
    manifest["slug"] = normalize_slug(str(manifest["slug"]))
    try:
        datetime.strptime(str(manifest["publishDate"]), "%Y-%m-%d")
    except ValueError:
        fail("publishDate must be YYYY-MM-DD")
    if manifest["category"] not in VALID_CATEGORIES:
        fail(f"Invalid category: {manifest['category']}")
    expected_draft = f"drafts/{manifest['slug']}.html"
    if manifest["draftPath"] != expected_draft:
        fail(f"draftPath must be {expected_draft}")
    if len(str(manifest["imageAlt"])) > 180:
        fail("imageAlt must be 180 characters or fewer")


def article_body(source: str) -> str:
    match = re.search(
        r'<article[^>]*class="[^"]*article-body[^"]*"[^>]*>(.*?)</article>',
        source,
        flags=re.I | re.S,
    )
    return match.group(1) if match else ""


def strip_html(source: str) -> str:
    source = re.sub(r"<script.*?</script>|<style.*?</style>", " ", source, flags=re.I | re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", source))).strip()


def word_count(source: str) -> int:
    return len(re.findall(r"\b[\w’'-]+\b", strip_html(article_body(source))))


def validate_draft(source: str, manifest: dict[str, Any], *, finalized: bool) -> list[str]:
    slug = manifest["slug"]
    errors: list[str] = []
    body = article_body(source)
    if not body:
        errors.append("missing article.article-body")
    if not re.search(r"<h1[^>]*>.+?</h1>", source, flags=re.I | re.S):
        errors.append("missing h1")
    description = re.search(r'<meta[^>]+name="description"[^>]+content="([^"]+)"', source, flags=re.I)
    if not description:
        errors.append("missing meta description")
    elif len(html.unescape(description.group(1))) > 160:
        errors.append("meta description exceeds 160 characters")
    count = word_count(source)
    if count < 1200 or count > 1600:
        errors.append(f"article word count is {count}; expected 1200-1600")
    internal_links = re.findall(r'href="/blog/[^"#]+', body, flags=re.I)
    if len(set(internal_links)) < 2:
        errors.append("fewer than two unique internal blog links")
    if "calendly.com/hello-apolloagent/30min" not in body:
        errors.append("missing strategy-call CTA")
    expected_og = f'{BASE_URL}/images/blog/{slug}-hero.webp'
    if expected_og not in source:
        errors.append("og:image does not reference the expected hero")
    has_placeholder = PLACEHOLDER in source
    has_hero = f'/images/blog/{slug}-hero.webp' in body and "<figure" in body
    if finalized:
        if has_placeholder:
            errors.append("hero placeholder remains")
        if not has_hero:
            errors.append("finalized hero figure is missing")
    elif not has_placeholder and not has_hero:
        errors.append("missing hero placeholder")
    return errors


def load_queue(root: Path) -> dict[str, Any]:
    queue = read_json(queue_path(root))
    if not isinstance(queue.get("queue"), list):
        fail("PUBLISH_QUEUE.json must contain a queue array")
    return queue


def find_queue_entries(queue: dict[str, Any], slug: str) -> list[dict[str, Any]]:
    return [entry for entry in queue["queue"] if entry.get("slug") == slug]


def upsert_staged_queue(root: Path, manifest: dict[str, Any]) -> None:
    queue = load_queue(root)
    slug = manifest["slug"]
    matches = find_queue_entries(queue, slug)
    if len(matches) > 1:
        fail(f"Duplicate queue entries for {slug}")
    other_date = [
        entry
        for entry in queue["queue"]
        if entry.get("publishDate") == manifest["publishDate"]
        and entry.get("slug") != slug
        and entry.get("status") not in {"skipped"}
    ]
    if other_date:
        fail(
            f"Publish date {manifest['publishDate']} already belongs to "
            + ", ".join(str(item.get("slug")) for item in other_date)
        )
    values = {
        "slug": slug,
        "title": manifest["title"],
        "status": "awaiting_image",
        "publishDate": manifest["publishDate"],
        "draftPath": manifest["draftPath"],
        "publishedUrl": None,
        "linkedInPosted": False,
        "category": manifest["category"],
    }
    if matches:
        if matches[0].get("status") in {"approved", "published"}:
            fail(f"Cannot restage queue entry with status {matches[0].get('status')}")
        matches[0].update(values)
    else:
        queue["queue"].append(values)
    write_json_atomic(queue_path(root), queue)


def command_stage(args: argparse.Namespace) -> None:
    root = root_dir()
    supplied = Path(args.manifest).expanduser().resolve()
    manifest = read_json(supplied)
    validate_manifest(manifest)
    slug = manifest["slug"]
    draft = root / "blog" / manifest["draftPath"]
    try:
        source = draft.read_text(encoding="utf-8")
    except FileNotFoundError:
        fail(f"Draft not found: {draft}")
    errors = validate_draft(source, manifest, finalized=False)
    if errors:
        fail("Draft validation failed: " + "; ".join(errors))
    with pipeline_lock(root):
        target = manifest_path(root, slug)
        existing = read_json(target) if target.exists() else {}
        for key in ("discordMessageId", "notifiedAt"):
            existing.pop(key, None)
        manifest["requestedAt"] = manifest.get("requestedAt") or now_iso()
        manifest["status"] = "awaiting_image"
        manifest["stagedAt"] = now_iso()
        manifest.update({key: value for key, value in existing.items() if key.startswith("history")})
        write_json_atomic(target, manifest)
        upsert_staged_queue(root, manifest)
    emit({
        "ok": True,
        "slug": slug,
        "status": "awaiting_image",
        "manifest": str(target),
        "imageRequest": {
            "filename": f"{slug}-hero",
            "outputFormat": "webp",
            "aspectRatio": "16:9",
            "quality": "high",
            "prompt": manifest["imagePrompt"],
        },
    })


def generated_candidates(manifest: dict[str, Any]) -> list[Path]:
    explicit = manifest.get("sourceMedia")
    values: list[Path] = []
    if explicit:
        path = Path(str(explicit)).expanduser()
        if path.exists():
            values.append(path)
    slug = manifest["slug"]
    directory = media_dir()
    if directory.exists():
        for suffix in ("webp", "png", "jpeg", "jpg"):
            values.extend(directory.glob(f"{slug}-hero---*.{suffix}"))
            values.extend(directory.glob(f"{slug}-hero.{suffix}"))
    return sorted(set(values), key=lambda path: path.stat().st_mtime, reverse=True)


def image_dimensions(path: Path) -> tuple[int, int]:
    result = subprocess.run(
        ["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
        text=True,
        capture_output=True,
        check=True,
    )
    width = re.search(r"pixelWidth: (\d+)", result.stdout)
    height = re.search(r"pixelHeight: (\d+)", result.stdout)
    if not width or not height:
        fail(f"Could not read image dimensions: {path}")
    return int(width.group(1)), int(height.group(1))


def optimize_webp(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp.webp")
    for quality in (85, 80, 75, 70, 65):
        subprocess.run(
            ["cwebp", "-quiet", "-q", str(quality), str(source), "-o", str(temp)],
            check=True,
            capture_output=True,
            text=True,
        )
        if temp.stat().st_size <= 200_000:
            break
    temp.replace(target)
    if target.stat().st_size > 250_000:
        fail(f"Optimized hero is still too large: {target.stat().st_size} bytes")


def figure_html(manifest: dict[str, Any], width: int, height: int) -> str:
    slug = manifest["slug"]
    alt = html.escape(str(manifest["imageAlt"]), quote=True)
    caption = html.escape(str(manifest["imageCaption"]), quote=False)
    return f'''<figure class="my-8">
            <img
              src="/images/blog/{slug}-hero.webp"
              alt="{alt}"
              width="{width}"
              height="{height}"
              loading="lazy"
              decoding="async"
              class="w-full rounded-xl shadow-lg"
            />
            <figcaption class="text-center text-sm text-slate-400 mt-3">{caption}</figcaption>
          </figure>'''


def first_paragraphs(source: str, count: int = 2) -> list[str]:
    body = article_body(source)
    values = [strip_html(item) for item in re.findall(r"<p(?:\s[^>]*)?>(.*?)</p>", body, flags=re.I | re.S)]
    return [item for item in values if item][:count]


def discord_message(manifest: dict[str, Any], source: str) -> str:
    paragraphs = first_paragraphs(source)
    preview = "\n\n".join(paragraphs)
    return (
        f"Blog draft ready for review\n\n"
        f"Title: {manifest['title']}\n"
        f"Slug: {manifest['slug']}\n"
        f"Target publish date: {manifest['publishDate']}\n"
        f"Topic selection: {manifest['topicSelection']}\n\n"
        f"Preview:\n{preview}\n\n"
        f"Fact-check: {manifest['factCheckSummary']}\n\n"
        f"Reply publish {manifest['slug']} to approve, or give feedback to revise."
    )


def command_finalize(args: argparse.Namespace) -> None:
    root = root_dir()
    slug = normalize_slug(args.slug)
    with pipeline_lock(root):
        path = manifest_path(root, slug)
        manifest = read_json(path)
        validate_manifest(manifest)
        candidates = generated_candidates(manifest)
        if not candidates:
            fail(f"No generated media found for {slug}")
        image_source = candidates[0]
        target = root / "images/blog" / f"{slug}-hero.webp"
        optimize_webp(image_source, target)
        width, height = image_dimensions(target)
        draft = root / "blog" / manifest["draftPath"]
        source = draft.read_text(encoding="utf-8")
        if PLACEHOLDER in source:
            source = source.replace(PLACEHOLDER, figure_html(manifest, width, height), 1)
            draft.write_text(source, encoding="utf-8")
        errors = validate_draft(source, manifest, finalized=True)
        if errors:
            fail("Final draft validation failed: " + "; ".join(errors))
        manifest.update({
            "status": "ready_for_notification",
            "finalizedAt": now_iso(),
            "sourceMedia": str(image_source),
            "heroPath": f"images/blog/{slug}-hero.webp",
            "heroBytes": target.stat().st_size,
            "wordCount": word_count(source),
        })
        write_json_atomic(path, manifest)
        message = discord_message(manifest, source)
    emit({
        "ok": True,
        "slug": slug,
        "status": "ready_for_notification",
        "heroPath": manifest["heroPath"],
        "heroBytes": manifest["heroBytes"],
        "wordCount": manifest["wordCount"],
        "discordMessage": message,
    })


def command_acknowledge(args: argparse.Namespace) -> None:
    root = root_dir()
    slug = normalize_slug(args.slug)
    message_id = str(args.message_id).strip()
    if not message_id:
        fail("A Discord message ID is required")
    with pipeline_lock(root):
        path = manifest_path(root, slug)
        manifest = read_json(path)
        if manifest.get("status") != "ready_for_notification":
            fail(f"Manifest status is {manifest.get('status')}, expected ready_for_notification")
        queue = load_queue(root)
        matches = find_queue_entries(queue, slug)
        if len(matches) != 1:
            fail(f"Expected exactly one queue entry for {slug}")
        matches[0]["status"] = "pending_review"
        manifest.update({
            "status": "pending_review",
            "discordMessageId": message_id,
            "notifiedAt": now_iso(),
        })
        write_json_atomic(queue_path(root), queue)
        write_json_atomic(path, manifest)
    emit({"ok": True, "slug": slug, "status": "pending_review", "discordMessageId": message_id})


def verify_slug(root: Path, slug: str) -> dict[str, Any]:
    manifest = read_json(manifest_path(root, slug))
    validate_manifest(manifest)
    draft = root / "blog" / manifest["draftPath"]
    hero = root / "images/blog" / f"{slug}-hero.webp"
    errors: list[str] = []
    if not draft.exists():
        errors.append("draft missing")
        source = ""
    else:
        source = draft.read_text(encoding="utf-8")
        errors.extend(validate_draft(source, manifest, finalized=True))
    if not hero.exists():
        errors.append("hero image missing")
    elif hero.stat().st_size > 250_000:
        errors.append(f"hero image too large: {hero.stat().st_size} bytes")
    queue = load_queue(root)
    matches = find_queue_entries(queue, slug)
    if len(matches) != 1:
        errors.append(f"expected one queue entry, found {len(matches)}")
    elif matches[0].get("status") != "pending_review":
        errors.append(f"queue status is {matches[0].get('status')}")
    if manifest.get("status") != "pending_review":
        errors.append(f"manifest status is {manifest.get('status')}")
    if not manifest.get("discordMessageId"):
        errors.append("Discord receipt missing")
    return {
        "ok": not errors,
        "slug": slug,
        "status": manifest.get("status"),
        "errors": errors,
        "artifacts": {
            "draft": str(draft),
            "hero": str(hero),
            "queueStatus": matches[0].get("status") if len(matches) == 1 else None,
            "discordMessageId": manifest.get("discordMessageId"),
        },
    }


def command_verify(args: argparse.Namespace) -> None:
    result = verify_slug(root_dir(), normalize_slug(args.slug))
    emit(result)
    if not result["ok"]:
        raise SystemExit(1)


def command_pending(args: argparse.Namespace) -> None:
    root = root_dir()
    items = []
    if jobs_dir(root).exists():
        for path in sorted(jobs_dir(root).glob("*.json")):
            manifest = read_json(path)
            if manifest.get("status") not in PENDING_STATUSES:
                continue
            if args.publish_date and manifest.get("publishDate") != args.publish_date:
                continue
            candidates = generated_candidates(manifest)
            items.append({
                "slug": manifest.get("slug"),
                "publishDate": manifest.get("publishDate"),
                "status": manifest.get("status"),
                "imageReady": bool(candidates),
                "imagePath": str(candidates[0]) if candidates else None,
                "manifest": str(path),
            })
    emit({"ok": True, "pending": items, "count": len(items)})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    stage = sub.add_parser("stage")
    stage.add_argument("manifest")
    stage.set_defaults(func=command_stage)
    pending = sub.add_parser("pending")
    pending.add_argument("--publish-date")
    pending.set_defaults(func=command_pending)
    finalize = sub.add_parser("finalize")
    finalize.add_argument("slug")
    finalize.set_defaults(func=command_finalize)
    acknowledge = sub.add_parser("acknowledge")
    acknowledge.add_argument("slug")
    acknowledge.add_argument("message_id")
    acknowledge.set_defaults(func=command_acknowledge)
    verify = sub.add_parser("verify")
    verify.add_argument("slug")
    verify.set_defaults(func=command_verify)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
