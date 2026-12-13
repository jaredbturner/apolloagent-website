#!/usr/bin/env python3
from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("draft_pipeline.py")
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class DraftPipelineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "website"
        self.media = Path(self.temp.name) / "media"
        (self.root / "blog/drafts").mkdir(parents=True)
        (self.root / "blog/image_jobs").mkdir(parents=True)
        (self.root / "images/blog").mkdir(parents=True)
        self.media.mkdir()
        (self.root / "blog/PUBLISH_QUEUE.json").write_text('{"queue": []}\n')
        self.env = os.environ | {
            "APOLLO_WEBSITE_ROOT": str(self.root),
            "OPENCLAW_GENERATED_MEDIA_DIR": str(self.media),
        }

    def tearDown(self) -> None:
        self.temp.cleanup()

    def run_cli(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["python3", str(SCRIPT), *args],
            env=self.env,
            text=True,
            capture_output=True,
            check=check,
        )

    def write_fixture(self, slug: str = "durable-test-post") -> Path:
        words = " ".join(["useful"] * 1200)
        html = f'''<!doctype html><html><head>
<meta name="description" content="A practical guide to durable AI automation for small businesses." />
<meta property="og:image" content="https://apolloagent.ai/images/blog/{slug}-hero.webp" />
</head><body><h1>Durable Test Post</h1>
<article class="article-body" data-category="business-automation">
<p>First preview paragraph for the review notification.</p>
<p>Second preview paragraph for the review notification.</p>
{words}
<a href="/blog/one">One</a><a href="/blog/two">Two</a>
<a href="https://calendly.com/hello-apolloagent/30min">Book</a>
{PLACEHOLDER}
<h2>First section</h2></article></body></html>'''
        (self.root / f"blog/drafts/{slug}.html").write_text(html)
        manifest = {
            "slug": slug,
            "title": "Durable Test Post",
            "publishDate": "2026-12-15",
            "category": "business-automation",
            "draftPath": f"drafts/{slug}.html",
            "imagePrompt": "A durable workflow",
            "imageAlt": "A durable workflow",
            "imageCaption": "A durable workflow waits for every required artifact.",
            "factCheckSummary": "Verified against primary sources.",
            "topicSelection": "Pipeline regression test.",
        }
        path = self.root / f"blog/image_jobs/{slug}.json"
        path.write_text(json.dumps(manifest))
        return path

    def test_full_stage_finalize_acknowledge_verify(self) -> None:
        manifest = self.write_fixture()
        staged = json.loads(self.run_cli("stage", str(manifest)).stdout)
        self.assertEqual(staged["status"], "awaiting_image")
        queue = json.loads((self.root / "blog/PUBLISH_QUEUE.json").read_text())
        self.assertEqual(queue["queue"][0]["status"], "awaiting_image")

        image = self.media / "durable-test-post-hero---test.png"
        image.write_bytes(PNG)
        finalized = json.loads(self.run_cli("finalize", "durable-test-post").stdout)
        self.assertEqual(finalized["status"], "ready_for_notification")
        self.assertIn("Reply publish durable-test-post", finalized["discordMessage"])
        self.assertTrue((self.root / "images/blog/durable-test-post-hero.webp").exists())

        before_ack = self.run_cli("verify", "durable-test-post", check=False)
        self.assertNotEqual(before_ack.returncode, 0)
        self.assertIn("Discord receipt missing", before_ack.stdout)

        ack = json.loads(self.run_cli("acknowledge", "durable-test-post", "123456789").stdout)
        self.assertEqual(ack["status"], "pending_review")
        verified = json.loads(self.run_cli("verify", "durable-test-post").stdout)
        self.assertTrue(verified["ok"])

    def test_same_date_cannot_select_second_topic(self) -> None:
        first = self.write_fixture("first-post")
        self.run_cli("stage", str(first))
        second = self.write_fixture("second-post")
        result = self.run_cli("stage", str(second), check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already belongs to first-post", result.stdout)


PLACEHOLDER = "<!-- HERO_IMAGE_PLACEHOLDER -->"

if __name__ == "__main__":
    unittest.main()
