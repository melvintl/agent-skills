import assert from "node:assert/strict";
import { cp, mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import { after, it } from "node:test";
import { fileURLToPath } from "node:url";
import { BACKGROUND_CONTEXT as context } from "@earendil-works/pi-roam/v1";
import { openPage, owner, person } from "@earendil-works/pi-roam/v1/testing";
import { WorkmuxApp } from "../contract.ts";

// Test an installed source layout with the host package outside the plugin directory.
const folder = await mkdtemp(join(tmpdir(), "workmux-plugin-"));
after(() => rm(folder, { recursive: true, force: true }));
await cp(fileURLToPath(new URL("../", import.meta.url)), folder, {
	recursive: true,
	filter: (source) => !["node_modules", "test"].includes(basename(source)),
});
const settings = {
	plugins: [folder],
	viewport: { width: 1240, height: 820, phone: false },
};
const app = `/?app=${WorkmuxApp}`;

it("opens the native Home tile, scans, and inspects the selected worktree", async () => {
	const page = await openPage({ ...settings, as: owner }, context);
	try {
		await page.open("/");
		const link = `[data-home-tiles] [data-app-tile="melvinl.workmux.tile"]`;
		await page.browser.wait(`!!document.querySelector(${JSON.stringify(link)})`);
		await page.browser.evaluate(`document.querySelector(${JSON.stringify(link)}).click()`);
		await page.browser.wait(`!!document.querySelector('input[aria-label="Filter worktrees"]')`);
		assert.equal(await page.browser.evaluate(`document.querySelector('h1')?.textContent`), "Workmux Control Centre");
		assert.equal(
			await page.browser.evaluate(`document.querySelectorAll('[aria-label="Workmux overview"] button').length`),
			3,
		);
		const review = '[aria-label="Workmux overview"] [data-tone="review"]';
		if (await page.browser.evaluate(`!document.querySelector(${JSON.stringify(review)}).disabled`)) {
			await page.browser.click(review);
			await page.browser.wait(
				`document.querySelector('section[aria-label="Worktrees"] h2')?.textContent === 'Needs review'`,
			);
			await page.browser.click(review);
		}
		const row = 'section[aria-label="Worktrees"] button[aria-expanded="false"]';
		if (await page.browser.evaluate(`!!document.querySelector(${JSON.stringify(row)})`)) {
			await page.browser.click(row);
			await page.browser.wait(`!!document.querySelector('[aria-label="Selected worktree"]')`);
			await page.browser.wait(`!document.body.innerText.includes('Reading Git status…')`);
			await page.browser.click('[aria-label="Worktree inspection"] button:nth-child(2)');
			if (await page.browser.evaluate(`!!document.querySelector('select[aria-label="tmux pane"]')`)) {
				assert.equal(
					await page.browser.evaluate(`!!document.querySelector('[aria-label="Selected worktree"] pre')`),
					false,
				);
				assert.equal(await page.browser.evaluate(`document.body.innerText.includes('View output')`), true);
				await page.browser.click('[aria-label="Selected worktree"] select + button');
				await page.browser.wait(`!!document.querySelector('[aria-label="Selected worktree"] pre')`);
			}
		}
		assert.deepEqual(page.browser.errors, []);
	} finally {
		await page.close(context);
	}
});

it("does not expose inventory on a non-owner's direct link", async () => {
	const page = await openPage({ ...settings, as: (server, ctx) => person(server, { name: "Guest" }, ctx) }, context);
	try {
		await page.open(app);
		await page.browser.wait(`document.body.innerText.includes('available only to the Pi owner')`);
		assert.equal(
			await page.browser.evaluate(`!!document.querySelector('input[aria-label="Filter worktrees"]')`),
			false,
		);
	} finally {
		await page.close(context);
	}
});
