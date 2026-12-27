import assert from "node:assert/strict";
import { it } from "node:test";
import { capture, parseChanges, parseWorktrees, workmuxPaths } from "../inventory.ts";

it("parses NUL-delimited worktree paths, detached HEAD and stale metadata", () => {
	const raw = [
		"worktree /repos/a",
		"HEAD abcdef012345",
		"branch refs/heads/main",
		"",
		"worktree /repos/linked with\nnewline",
		"HEAD 1234567890",
		"detached",
		"prunable gitdir missing",
		"",
		"",
	].join("\0");
	assert.deepEqual(parseWorktrees(raw), [
		{ path: "/repos/a", branch: "main", main: true },
		{ path: "/repos/linked with\nnewline", branch: "Detached · 12345678", main: false, note: "Missing or stale" },
	]);
});

it("counts both sides of tracked edits, without counting rename sources or conflicts twice", () => {
	const raw = [
		"# branch.upstream origin/main",
		"# branch.ab +2 -1",
		"1 MM N... 100644 100644 100644 0000 0000 edits here",
		"2 R. N... 100644 100644 100644 0000 0000 R100 moved here",
		"original\nname",
		"u UU N... 100644 100644 100644 100644 0000 0000 0000 conflict",
		"? new folder/",
		"",
	].join("\0");
	const result = parseChanges(raw);
	assert.deepEqual(
		[result.total, result.staged, result.unstaged, result.untracked, result.conflicts],
		[4, 2, 1, 1, 1],
	);
	assert.deepEqual([result.upstream, result.ahead, result.behind], ["origin/main", 2, 1]);
	assert.equal(result.files[1]?.before, "original\nname");
	assert.equal(result.files[1]?.file, "moved here");
	assert.equal(result.files[2]?.file, "conflict");
});

it("caps returned file entries without losing totals", () => {
	const result = parseChanges(Array.from({ length: 310 }, (_, i) => `? ${i}`).join("\0"));
	assert.equal(result.untracked, 310);
	assert.equal(result.files.length, 300);
});

it("refuses a pane argument that is not a tmux pane ID", async () => {
	const result = await capture("/not-a-tree", "-t other");
	assert.ok(result.error);
	assert.equal(result.text, "");
});

it("keeps marked Workmux checkouts and their primary checkout, not ordinary or stale worktrees", () => {
	const rows = [
		{ path: "/repos/parent", branch: "main", main: true },
		{ path: "/linked/mux-tree", branch: "topic/mux", main: false },
		{ path: "/linked/adopted", branch: "topic/adopted", main: false },
		{ path: "/linked/plain", branch: "topic/plain", main: false },
		{ path: "/first/ambiguous", branch: "topic/first", main: false },
		{ path: "/second/ambiguous", branch: "topic/second", main: false },
		{ path: "/linked/missing", branch: "topic/missing", main: false, note: "Missing or stale" },
	];
	const keys = new Set([
		"branch.topic/mux.workmux-base",
		"branch.topic/missing.workmux-base",
		"workmux.worktree.adopted.mode",
		"workmux.worktree.adopted.attachment",
		"workmux.worktree.ambiguous.mode",
		"workmux.worktree.ambiguous.window-token",
	]);
	assert.deepEqual(workmuxPaths(rows, keys), new Set(["/linked/mux-tree", "/linked/adopted", "/repos/parent"]));
	assert.deepEqual(workmuxPaths(rows, new Set(["branch.main.workmux-base"])), new Set());
});
