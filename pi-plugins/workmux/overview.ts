import type { Worktree } from "./contract.ts";

export type Panel = "all" | "active" | "review";
const statuses = {
	working: { label: "Working", tone: "active" },
	waiting: { label: "Waiting for input", tone: "review" },
	done: { label: "Finished", tone: "review" },
} as const;

export function describeStatus(status: string): { label: string; tone: string } {
	return status === "working" || status === "waiting" || status === "done"
		? statuses[status]
		: { label: status, tone: "neutral" };
}

export function worktreeOverview(trees: readonly Worktree[]) {
	const working = new Set<string>();
	let review = 0;
	const rows = trees
		.map((tree) => {
			const active = tree.panes.some((pane) => pane.status === "working");
			const waiting = tree.panes.some((pane) => pane.status === "waiting");
			const finished = tree.panes.some((pane) => pane.status === "done");
			if (waiting || finished) review++;
			for (const pane of tree.panes) if (pane.status === "working") working.add(pane.id);
			const ordered = ["waiting", "working", "done"];
			const tracked = tree.panes.filter((pane) => pane.status);
			const rank = (status: string) => (ordered.includes(status) ? ordered.indexOf(status) : ordered.length);
			const uniqueStatuses = [...new Set(tracked.flatMap((pane) => (pane.status ? [pane.status] : [])))].sort(
				(a, b) => rank(a) - rank(b),
			);
			const task =
				tracked.find((pane) => pane.status === uniqueStatuses[0] && pane.title) ??
				tracked.find((pane) => pane.title);
			return {
				tree,
				active,
				review: waiting || finished,
				order: waiting ? 0 : active ? 1 : finished ? 2 : tree.dirty ? 3 : tree.panes.length ? 4 : 5,
				statuses: uniqueStatuses,
				title: task?.title?.replace(/^[✳✻✽]\s*/, ""),
				sessions: [...new Set(tree.panes.map((pane) => pane.session))],
			};
		})
		.sort((a, b) => a.order - b.order);
	return { rows, active: working.size, review };
}
