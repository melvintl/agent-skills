import assert from "node:assert/strict";
import { it } from "node:test";
import type { Worktree } from "../contract.ts";
import { worktreeOverview } from "../overview.ts";

function worktree(name: string, panes: Worktree["panes"] = []): Worktree {
	return { path: `/repos/${name}`, repo: `/repos/${name}`, branch: "main", main: true, panes };
}
function pane(id: string, status: string, title = "", session = "main"): Worktree["panes"][number] {
	return { id, status, title, session, window: "agents", command: "agent" };
}
it("counts unique working agents and worktrees with a review signal, with waiting first", () => {
	const overview = worktreeOverview([
		worktree("empty"),
		worktree("finished", [pane("%1", "done"), pane("%2", "done")]),
		worktree("working", [pane("%3", "working"), pane("%3", "working", "", "linked")]),
		worktree("mixed", [pane("%4", "working", "A task"), pane("%5", "waiting", "✳ Choose an option")]),
	]);
	assert.equal(overview.active, 2);
	assert.equal(overview.review, 2);
	assert.deepEqual(
		overview.rows.map((row) => row.tree.path),
		["/repos/mixed", "/repos/working", "/repos/finished", "/repos/empty"],
	);
	assert.equal(overview.rows[0]?.title, "Choose an option");
	assert.deepEqual(overview.rows[1]?.sessions, ["main", "linked"]);
});
