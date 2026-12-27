import { execFile } from "node:child_process";
import { lstat, readdir, realpath } from "node:fs/promises";
import { homedir } from "node:os";
import { basename, isAbsolute, join, normalize, sep } from "node:path";
import { promisify, stripVTControlCharacters } from "node:util";
import type { Capture, Changes, Snapshot, Worktree } from "./contract.ts";

const home = homedir();
const root = join(home, "myprojects");
const workmux = "/opt/homebrew/bin/workmux";
const tmux = "/opt/homebrew/bin/tmux";
const gitBin = "/usr/bin/git";
const runFile = promisify(execFile);
// Fixed argv, no shell and no inherited Git/TMUX overrides. Both Git's optional index writes and fsmonitor hooks are off.
const env = {
	HOME: home,
	PATH: "/opt/homebrew/bin:/usr/bin:/bin",
	LANG: "en_US.UTF-8",
	TMPDIR: process.env.TMPDIR,
	XDG_CONFIG_HOME: process.env.XDG_CONFIG_HOME,
	XDG_STATE_HOME: process.env.XDG_STATE_HOME,
	XDG_DATA_HOME: process.env.XDG_DATA_HOME,
	GIT_OPTIONAL_LOCKS: "0",
	GIT_CONFIG_COUNT: "1",
	GIT_CONFIG_KEY_0: "core.fsmonitor",
	GIT_CONFIG_VALUE_0: "false",
};
const run = async (file: string, args: string[], cwd = home) =>
	(await runFile(file, args, { cwd, env, timeout: 5000, killSignal: "SIGKILL", maxBuffer: 2 * 1024 * 1024 })).stdout;
const git = (path: string, args: string[]) => run(gitBin, ["--no-optional-locks", "-C", path, ...args]);
const exists = (path: string) =>
	lstat(path).then(
		() => true,
		() => false,
	);
const canonical = (path: string) => realpath(path).catch(() => normalize(path));
const isPath = (value: unknown): value is string =>
	typeof value === "string" && isAbsolute(value) && !value.includes("\0");
const under = (path: string, parent: string) => path === parent || path.startsWith(parent + sep);
const text = (value: unknown) => (typeof value === "string" ? value : "");
const US = "\x1f";

export function parseWorktrees(raw: string): Omit<Worktree, "repo" | "panes">[] {
	const rows: Omit<Worktree, "repo" | "panes">[] = [];
	let row: (typeof rows)[number] | undefined;
	for (const field of raw.split("\0")) {
		if (field.startsWith("worktree ")) {
			row = { path: field.slice(9), branch: "Unknown branch", main: rows.length === 0 };
			if (isPath(row.path)) rows.push(row);
			else row = undefined;
		} else if (row && field.startsWith("HEAD ")) {
			row.branch = `Detached · ${field.slice(5, 13)}`;
		} else if (row && field.startsWith("branch refs/heads/")) {
			row.branch = field.slice(18);
		} else if (row && /^prunable(?: |$)/.test(field)) {
			row.note = "Missing or stale";
		} else if (row && /^locked(?: |$)/.test(field)) {
			row.note = "Locked";
		} else if (row && field === "bare") {
			row.branch = "Bare repository";
			row.note = "Bare";
		}
	}
	return rows;
}

type GitCheckout = ReturnType<typeof parseWorktrees>[number];

// Workmux list includes plain Git worktrees, so filter on metadata written by the installed Workmux version.
// A branch marker survives closing a window. Per-handle metadata also covers worktrees opened by Workmux.
export function workmuxPaths(rows: readonly GitCheckout[], keys: ReadonlySet<string>): Set<string> {
	const counts = new Map<string, number>();
	for (const row of rows) {
		const handle = basename(row.path);
		counts.set(handle, (counts.get(handle) ?? 0) + 1);
	}
	const paths = new Set<string>();
	for (const row of rows) {
		if (row.main || row.note === "Bare" || row.note === "Missing or stale") continue;
		const handle = basename(row.path);
		const marker = `workmux.worktree.${handle}`;
		if (
			keys.has(`branch.${row.branch}.workmux-base`) ||
			(counts.get(handle) === 1 &&
				keys.has(`${marker}.mode`) &&
				(keys.has(`${marker}.attachment`) || keys.has(`${marker}.window-token`)))
		)
			paths.add(row.path);
	}
	if (paths.size) for (const row of rows) if (row.main) paths.add(row.path);
	return paths;
}

async function workmuxKeys(repo: string): Promise<Set<string>> {
	try {
		const keys = await git(repo, [
			"config",
			"--local",
			"--null",
			"--name-only",
			"--get-regexp",
			"^(branch\\..*\\.workmux-base|workmux\\.worktree\\..*\\.(mode|attachment|window-token))$",
		]);
		return new Set(keys.split("\0").filter(Boolean));
	} catch (error) {
		// Git config exits 1 when no key matches, which is normal for an unrelated repository.
		if (error && typeof error === "object" && "code" in error && error.code === 1) return new Set();
		throw error;
	}
}

export function parseChanges(raw: string): Changes {
	const out: Changes = { files: [], total: 0, staged: 0, unstaged: 0, untracked: 0, conflicts: 0 };
	const records = raw.split("\0");
	for (let i = 0; i < records.length; i++) {
		const row = records[i] ?? "";
		if (row.startsWith("# branch.upstream ")) out.upstream = row.slice(18);
		const ab = /^# branch\.ab \+(\d+) -(\d+)$/.exec(row);
		if (ab) {
			out.ahead = Number(ab[1]);
			out.behind = Number(ab[2]);
		}
		const kind = row[0];
		if (!kind || !["1", "2", "u", "?"].includes(kind) || row[1] !== " ") continue;
		const fixed = kind === "1" ? 8 : kind === "2" ? 9 : kind === "u" ? 10 : 1;
		let offset = 0;
		for (let n = 0; n < fixed; n++) offset = row.indexOf(" ", offset) + 1;
		const file = row.slice(offset);
		const before = kind === "2" ? records[++i] : undefined;
		const index = kind === "?" ? "?" : row.charAt(2);
		const working = kind === "?" ? "?" : row.charAt(3);
		out.total++;
		if (kind === "?") out.untracked++;
		else if (kind === "u") out.conflicts++;
		else {
			if (index !== ".") out.staged++;
			if (working !== ".") out.unstaged++;
		}
		if (out.files.length < 300)
			out.files.push({ file, ...(before === undefined ? {} : { before }), index, working, kind });
	}
	return out;
}

type Pane = Worktree["panes"][number];
type LivePane = Pane & { cwd: string; socket: string; server: string };
async function livePanes(): Promise<LivePane[]> {
	const format = [
		"pid",
		"socket_path",
		"pane_id",
		"session_name",
		"window_name",
		"pane_current_path",
		"pane_current_command",
		"pane_dead",
	]
		.map((x) => `#{${x}}`)
		.join(US);
	const raw = await run(tmux, ["-N", "list-panes", "-a", "-F", format]);
	const rows: LivePane[] = [];
	for (const line of raw.split("\n")) {
		// tmux vis-escapes the separator when writing its command output.
		const parts = line.split("\\037");
		const [server, socket, id, session, window, cwd, command, dead] = parts;
		if (
			parts.length !== 8 ||
			!server ||
			!socket ||
			!id ||
			!/^%\d+$/.test(id) ||
			!session ||
			window === undefined ||
			cwd === undefined ||
			command === undefined ||
			dead !== "0"
		)
			continue;
		rows.push({ id, session, window, command, cwd, socket, server });
	}
	return rows;
}

type WorkmuxTree = { path?: unknown; project_path?: unknown; has_uncommitted_changes?: unknown };
type Agent = {
	pane_id?: unknown;
	workdir?: unknown;
	session?: unknown;
	status?: unknown;
	agent_kind?: unknown;
	title?: unknown;
};
type Status = { context?: { backend?: unknown; instance?: unknown }; agents: Agent[] };
const json = async (args: string[]): Promise<unknown> => JSON.parse(await run(workmux, args));

async function mapLimited<T, U>(values: T[], f: (value: T) => Promise<U>): Promise<U[]> {
	const results: U[] = [];
	let next = 0;
	await Promise.all(
		Array.from({ length: Math.min(values.length, 6) }, async () => {
			while (next < values.length) {
				const i = next++;
				const value = values[i];
				if (value !== undefined) results[i] = await f(value);
			}
		}),
	);
	return results;
}

async function gather(): Promise<{ view: Snapshot; live: LivePane[] }> {
	const warnings: string[] = [];
	const [listed, status, panes, entries] = await Promise.all([
		json(["list", "--all", "--json"])
			.then((value) => {
				if (!Array.isArray(value)) throw new Error();
				return value.filter((x) => x && typeof x === "object") as WorkmuxTree[];
			})
			.catch(() => {
				warnings.push("Workmux worktree list unavailable; showing Git discovery.");
				return [];
			}),
		json(["status", "--all", "--json"])
			.then((value) => {
				const parsed = value as Status;
				if (!Array.isArray(parsed?.agents)) throw new Error();
				return parsed;
			})
			.catch(() => {
				warnings.push("Workmux agent status unavailable.");
				return undefined;
			}),
		livePanes().catch(() => {
			warnings.push("No local tmux server or pane listing available.");
			return undefined;
		}),
		readdir(root, { withFileTypes: true }).catch(() => {
			warnings.push("Could not read ~/myprojects.");
			return [];
		}),
	]);
	const live = panes ?? [];
	const dirty = new Map<string, boolean>();
	const candidates = new Set<string>();
	for (const item of listed) {
		if (isPath(item.project_path)) candidates.add(item.project_path);
		if (isPath(item.path) && typeof item.has_uncommitted_changes === "boolean")
			dirty.set(await canonical(item.path), item.has_uncommitted_changes);
	}
	const local = await mapLimited(
		entries.filter((entry) => entry.isDirectory()),
		async (entry) => {
			const path = join(root, entry.name);
			return (await exists(join(path, ".git"))) ? path : undefined;
		},
	);
	for (const path of local) if (path) candidates.add(path);
	const lists = await mapLimited([...candidates], (path) =>
		git(path, ["worktree", "list", "--porcelain", "-z"])
			.then(parseWorktrees)
			.catch(() => []),
	);
	const skipped = lists.filter((list) => list.length === 0).length;
	if (skipped)
		warnings.push(
			`${skipped} Git ${skipped === 1 ? "entry could" : "entries could"} not be read (missing or invalid metadata, or a timeout).`,
		);
	const trees = new Map<string, Worktree>();
	const repos = new Map<string, GitCheckout[]>();
	for (const list of lists) {
		const first = list[0];
		if (!first) continue;
		const repo = await canonical(first.path);
		if (!repos.has(repo)) repos.set(repo, list);
	}
	const visible = new Set<string>();
	await mapLimited([...repos], async ([repo, list]) => {
		const keys = await workmuxKeys(repo).catch(() => {
			warnings.push(`Could not read Workmux metadata for ${basename(repo)}.`);
			return new Set<string>();
		});
		const allowed = workmuxPaths(list, keys);
		for (const row of list) {
			const path = await canonical(row.path);
			if (allowed.has(row.path)) visible.add(path);
			const hint = dirty.get(path);
			trees.set(path, { ...row, path, repo, ...(hint === undefined ? {} : { dirty: hint }), panes: [] });
		}
	});
	const byDepth = [...trees.values()]
		.filter((tree) => tree.note !== "Bare" && tree.note !== "Missing or stale")
		.sort((a, b) => b.path.length - a.path.length);
	const context = status?.context;
	const instance =
		context?.backend === "tmux" && isPath(context.instance) ? await canonical(context.instance) : undefined;
	const localServerMatches = live[0] && instance === (await canonical(live[0].socket));
	if (status?.agents.length && live.length && !localServerMatches)
		warnings.push("Workmux reports a different multiplexer instance. Agent status is not matched.");
	const agents = new Map<string, { path: string; data: Agent }>();
	if (localServerMatches) {
		for (const data of status?.agents ?? []) {
			if (data && isPath(data.workdir) && typeof data.pane_id === "string")
				agents.set(data.pane_id, { path: await canonical(data.workdir), data });
		}
	}
	const seen = new Set<string>();
	for (const pane of live) {
		const key = JSON.stringify([pane.id, pane.session]);
		if (seen.has(key)) continue;
		seen.add(key);
		const tracked = agents.get(pane.id);
		const agentTree = tracked && trees.get(tracked.path);
		const cwd = pane.cwd ? await canonical(pane.cwd) : "";
		const tree = agentTree ?? byDepth.find((row) => under(cwd, row.path));
		if (!tree) continue;
		tree.panes.push({
			id: pane.id,
			session: pane.session,
			window: pane.window,
			command: pane.command,
			...(agentTree && tracked
				? {
						status: text(tracked.data.status),
						agent: text(tracked.data.agent_kind),
						title: text(tracked.data.title),
					}
				: {}),
		});
	}
	return {
		live,
		view: {
			at: Date.now(),
			agentStatusAvailable: Boolean(
				panes && status && context?.backend === "tmux" && (!status.agents.length || localServerMatches),
			),
			warnings: warnings.sort(),
			trees: [...trees.values()]
				.filter((tree) => visible.has(tree.path))
				.sort(
					(a, b) =>
						basename(a.repo).localeCompare(basename(b.repo)) ||
						a.repo.localeCompare(b.repo) ||
						Number(b.main) - Number(a.main) ||
						a.branch.localeCompare(b.branch),
				),
		},
	};
}

let last: Awaited<ReturnType<typeof gather>> | undefined;
let pending: ReturnType<typeof gather> | undefined;
async function current(fresh = false) {
	if (pending) return pending;
	if (!fresh && last && Date.now() - last.view.at < 2000) return last;
	pending = gather()
		.then((value) => {
			last = value;
			return value;
		})
		.finally(() => {
			pending = undefined;
		});
	return pending;
}
export async function scan(): Promise<Snapshot> {
	return (await current(true)).view;
}
export async function changes(path: string): Promise<Changes> {
	const tree = (await current()).view.trees.find((tree) => tree.path === path);
	if (!tree || tree.note === "Bare" || tree.note === "Missing or stale")
		return { ...parseChanges(""), error: "No available Git checkout at this worktree." };
	try {
		// An absent/replaced checkout must not fall back to an enclosing repository.
		if (!(await exists(join(path, ".git")))) throw new Error();
		return parseChanges(await git(path, ["status", "--porcelain=v2", "--branch", "--untracked-files=normal", "-z"]));
	} catch {
		return {
			...parseChanges(""),
			error: "Git status unavailable (checkout missing, unreadable, too large, or timed out).",
		};
	}
}
export async function capture(path: string, id: string): Promise<Capture> {
	const failed = {
		text: "",
		clipped: false,
		error: "This pane is no longer associated with the worktree, or tmux is unavailable. Refresh and try again.",
	};
	if (!/^%\d+$/.test(id)) return failed;
	const { view, live } = await current(true);
	const pane = live.find((pane) => pane.id === id);
	if (!pane || !view.trees.some((tree) => tree.path === path && tree.panes.some((pane) => pane.id === id)))
		return failed;
	try {
		const server = (
			await run(tmux, ["-N", "-S", pane.socket, "display-message", "-p", "-t", id, "#{pid} #{pane_id}"])
		).trim();
		if (server !== `${pane.server} ${id}`) return failed;
		const raw = await run(tmux, ["-N", "-S", pane.socket, "capture-pane", "-p", "-t", id, "-S", "-200"]);
		const clean = stripVTControlCharacters(raw).trimEnd().split("\n").slice(-200).join("\n");
		return { text: clean.slice(-48000), clipped: clean.length > 48000 };
	} catch {
		return failed;
	}
}
