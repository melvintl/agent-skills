import { arr, bool, int, method, obj, opt, Server, type Static, str } from "@earendil-works/pi-roam/v1";
import { workmuxPlugin } from "./plugin.ts";

export const WorkmuxApp = workmuxPlugin.app("dashboard");
const Pane = obj({
	id: str(),
	session: str(),
	window: str(),
	command: str(),
	status: opt(str()),
	agent: opt(str()),
	title: opt(str()),
});
const Tree = obj({
	path: str(),
	repo: str(),
	branch: str(),
	main: bool(),
	note: opt(str()),
	dirty: opt(bool()),
	panes: arr(Pane),
});
const Snapshot = obj({ at: int(), agentStatusAvailable: opt(bool()), warnings: arr(str()), trees: arr(Tree) });
const Change = obj({ file: str(), before: opt(str()), index: str(), working: str(), kind: str() });
const Changes = obj({
	files: arr(Change),
	total: int(),
	staged: int(),
	unstaged: int(),
	untracked: int(),
	conflicts: int(),
	upstream: opt(str()),
	ahead: opt(int()),
	behind: opt(int()),
	error: opt(str()),
});
const Capture = obj({ text: str(), error: opt(str()), clipped: bool() });
export type Worktree = Static<typeof Tree>;
export type Snapshot = Static<typeof Snapshot>;
export type Changes = Static<typeof Changes>;
export type Capture = Static<typeof Capture>;

export const Workmux = workmuxPlugin.remote("read", {
	version: 1,
	params: {},
	hostAddress: () => Server(),
	admission: obj({}),
	methods: {
		scan: method(undefined, Snapshot),
		changes: method(obj({ path: str({ max: 4096 }) }), Changes),
		capture: method(obj({ path: str({ max: 4096 }), pane: str({ max: 24 }) }), Capture),
	},
});
