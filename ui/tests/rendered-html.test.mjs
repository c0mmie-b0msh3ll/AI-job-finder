import assert from "node:assert/strict";
import { access, readFile } from "node:fs/promises";
import test from "node:test";

test("builds the branded FreshApply shell", async () => {
  const [layout, page] = await Promise.all([
    readFile(new URL("../app/layout.tsx", import.meta.url), "utf8"),
    readFile(new URL("../app/page.tsx", import.meta.url), "utf8"),
    access(new URL("../dist/server/index.js", import.meta.url)),
    access(new URL("../public/og.png", import.meta.url)),
  ]);
  assert.match(layout, /lang="vi"/i);
  assert.match(layout, /FreshApply — Kể một lần, canh job mỗi ngày/i);
  assert.match(layout, /og\.png/i);
  assert.match(page, /FreshApplyApp/);
  assert.doesNotMatch(layout + page, /codex-preview|react-loading-skeleton|Your site is taking shape/i);
});

test("onboarding uses real task candidates and keeps resume user-triggered", async () => {
  const onboarding = await readFile(
    new URL("../app/components/OnboardingExperience.tsx", import.meta.url), "utf8"
  );
  assert.match(onboarding, /match\.candidate\.observed/);
  assert.match(onboarding, /Không dùng title giả/);
  assert.match(onboarding, /\/jobs\/\$\{job\.entity_id\}\/resume/);
  assert.doesNotMatch(onboarding, /demoTitles|fakeTitles|setInterval\(.*progress/is);
});

test("removes starter artifacts and keeps reduced-motion safeguards", async () => {
  const [page, layout, css, packageJson] = await Promise.all([
    readFile(new URL("../app/page.tsx", import.meta.url), "utf8"),
    readFile(new URL("../app/layout.tsx", import.meta.url), "utf8"),
    readFile(new URL("../app/globals.css", import.meta.url), "utf8"),
    readFile(new URL("../package.json", import.meta.url), "utf8"),
  ]);
  assert.match(page, /FreshApplyApp/);
  assert.match(layout, /FreshApply/);
  assert.match(css, /prefers-reduced-motion:\s*reduce/);
  assert.match(css, /motion-off/);
  assert.doesNotMatch(packageJson, /react-loading-skeleton/);
  await assert.rejects(access(new URL("../app/_sites-preview/SkeletonPreview.tsx", import.meta.url)));
  await assert.rejects(access(new URL("../app/_sites-preview/preview.css", import.meta.url)));
});
