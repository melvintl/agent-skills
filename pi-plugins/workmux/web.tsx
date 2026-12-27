import { defineFacet, Translations } from "@earendil-works/pi-roam/v1";
import {
	AppsIcon,
	appView,
	CallSplitIcon,
	ExpandMoreIcon,
	homePath,
	RefreshIcon,
	SearchIcon,
	TerminalIcon,
	useAction,
	useHeld,
	useMe,
} from "@earendil-works/pi-roam/v1/web";
import { type HomeTileProps, homePart, type PixelGlyph } from "@earendil-works/pi-roam/v1/web/home";
import { useEffect, useEffectEvent, useLayoutEffect, useState } from "react";
import { type Capture, type Changes, type Snapshot, Workmux, WorkmuxApp, type Worktree } from "./contract.ts";
import { messages } from "./messages.ts";
import { describeStatus, type Panel, worktreeOverview } from "./overview.ts";
import { workmuxPlugin } from "./plugin.ts";
import s from "./workmux.module.css";

export default defineFacet((_host, self) => {
	appView(self, { id: WorkmuxApp, title: messages.message("title"), icon: TerminalIcon, component: Dashboard });
	homePart(self, { slot: "tile", part: workmuxPlugin.id("tile"), component: Tile });
	self.contribute(Translations, messages.translations);
});
const glyph: PixelGlyph = {
	columns: 5,
	cells: [
		[1, 0, "cyan"],
		[2, 1, "cyan"],
		[3, 0, "cyan"],
		[3, 3, "blue"],
		[3, 4, "blue"],
	],
};
function useOwner() {
	const me = useMe();
	return me?.kind === "person" && me.owner;
}
function Tile({ onTile }: HomeTileProps) {
	const owner = useOwner();
	useLayoutEffect(() => {
		onTile(owner ? { title: "Workmux", glyph, path: homePath([], WorkmuxApp) } : null);
	}, [onTile, owner]);
	return null;
}
function Dashboard() {
	const owner = useOwner();
	const hold = useHeld(Workmux, owner ? {} : undefined, []);
	return (
		<main className={s.page} aria-label="Workmux dashboard">
			{hold.kind === "ready" ? (
				<Inventory held={hold.held} />
			) : (
				<p className={s.muted}>
					{!owner
						? "Workmux is available only to the Pi owner."
						: hold.kind === "loading"
							? "Connecting to Workmux…"
							: "Workmux data is unavailable."}
				</p>
			)}
		</main>
	);
}
type Held = Extract<ReturnType<typeof useHeld<typeof Workmux>>, { kind: "ready" }>["held"];
const base = (path: string) => path.split("/").at(-1) || path;

const metrics = [
	{ id: "all", label: "Workmux worktrees" },
	{ id: "active", label: "Active agents", caption: "Reporting Working" },
	{ id: "review", label: "Needs review", caption: "Waiting or finished worktrees" },
] as const;

function Inventory({ held }: { held: Held }) {
	const [data, setData] = useState<Snapshot>();
	const [filter, setFilter] = useState("");
	const [panel, setPanel] = useState<Panel>("all");
	const [choice, setChoice] = useState<string>();
	const scan = useAction(held);
	async function refresh() {
		const answer = await scan.run((ctx) => held.plain.scan(ctx));
		if (answer.kind === "done") setData(answer.value);
	}
	const firstScan = useEffectEvent(refresh);
	useEffect(() => {
		void firstScan();
	}, []);
	const trees = data?.trees ?? [];
	const repos = new Set(trees.map((tree) => tree.repo)).size;
	const { rows, active, review } = worktreeOverview(trees);
	const statusUnavailable = data?.agentStatusAvailable === false;
	const selectedPanel = statusUnavailable ? "all" : panel;
	const counts = { all: trees.filter((tree) => !tree.main).length, active, review };
	const q = filter.trim().toLowerCase();
	const matching = rows.filter((row) => {
		if ((selectedPanel === "active" && !row.active) || (selectedPanel === "review" && !row.review)) return false;
		const { tree } = row;
		return (
			!q ||
			[
				tree.repo,
				tree.path,
				tree.branch,
				row.title,
				...row.sessions,
				...row.statuses,
				...row.statuses.map((status) => describeStatus(status).label),
			].some((value) => value?.toLowerCase().includes(q))
		);
	});
	return (
		<div className={s.surface}>
			<header className={s.header}>
				<div>
					<div className={s.kicker}>LOCAL WORKSPACE</div>
					<div className={s.heading}>
						<span className={s.brand}>
							<AppsIcon aria-hidden="true" />
						</span>
						<h1>Workmux Control Centre</h1>
					</div>
					<p className={s.muted}>Workmux worktrees, their parent repositories and agent activity.</p>
				</div>
				<div className={s.headerRight}>
					<span className={s.badge}>Read-only</span>
					<button type="button" className={s.refresh} onClick={() => void refresh()} disabled={scan.pending}>
						<RefreshIcon aria-hidden="true" />
						{scan.pending ? "Scanning…" : "Refresh"}
					</button>
				</div>
			</header>
			<section className={s.metrics} aria-label="Workmux overview">
				{metrics.map((metric) => {
					const unavailable = !data || (metric.id !== "all" && statusUnavailable);
					return (
						<button
							type="button"
							className={s.metric}
							key={metric.id}
							data-tone={metric.id}
							aria-pressed={selectedPanel === metric.id}
							disabled={unavailable}
							onClick={() => setPanel(selectedPanel === metric.id ? "all" : metric.id)}
						>
							<span className={s.metricLabel}>
								<span className={s.dot} />
								{metric.label}
							</span>
							<strong>{unavailable ? "—" : counts[metric.id]}</strong>
							<span className={s.metricCaption}>
								{metric.id === "all"
									? data
										? `${repos} parent ${repos === 1 ? "repository" : "repositories"} also shown`
										: "Discovered on this Mac"
									: statusUnavailable
										? "Status unavailable"
										: metric.caption}
							</span>
						</button>
					);
				})}
			</section>
			{scan.error && (
				<p role="alert" className={s.notice}>
					{scan.error}
				</p>
			)}
			{data ? (
				<section className={s.list} aria-label="Worktrees">
					<div className={s.toolbar}>
						<div className={s.listHeading}>
							<h2>
								{selectedPanel === "active"
									? "Working now"
									: selectedPanel === "review"
										? "Needs review"
										: "Worktrees"}
							</h2>
							<span className={s.badge}>{matching.length}</span>
						</div>
						<label className={s.search}>
							<SearchIcon aria-hidden="true" />
							<input
								type="search"
								aria-label="Filter worktrees"
								placeholder="Filter worktrees…"
								value={filter}
								onChange={(e) => setFilter(e.target.value)}
							/>
						</label>
					</div>
					<div className={s.scanline}>
						<time dateTime={new Date(data.at).toISOString()}>
							Updated{" "}
							{new Date(data.at).toLocaleTimeString([], {
								hour: "numeric",
								minute: "2-digit",
								second: "2-digit",
							})}
						</time>
						{!!data.warnings.length && (
							<details>
								<summary>
									{data.warnings.length} scan {data.warnings.length === 1 ? "note" : "notes"}
								</summary>
								<ul>
									{data.warnings.map((warning) => (
										<li key={warning}>{warning}</li>
									))}
								</ul>
							</details>
						)}
					</div>
					<div className={s.rows}>
						{matching.map((row) => {
							const { tree } = row;
							const opened = choice === tree.path;
							const statuses = row.statuses.length
								? row.statuses.map(describeStatus)
								: [{ label: tree.note ?? (row.sessions.length ? "Untracked" : "No pane"), tone: "neutral" }];
							return (
								<div className={s.entry} key={tree.path}>
									<button
										type="button"
										className={s.row}
										aria-expanded={opened}
										onClick={() => setChoice(opened ? undefined : tree.path)}
										title={tree.path}
									>
										<span className={s.branchIcon}>
											<CallSplitIcon aria-hidden="true" />
										</span>
										<span className={s.rowText}>
											<span className={s.rowLine}>
												<strong>{base(tree.repo)}</strong>
												{tree.main && <span className={s.tag}>Primary</span>}
												{tree.dirty && <span className={s.tag}>Local changes</span>}
											</span>
											<code className={s.branch}>{tree.branch}</code>
											<span className={s.task}>
												{row.title || (row.statuses.length ? "Tracked by Workmux" : "No tracked agent")}
											</span>
										</span>
										<span className={s.rowMeta}>
											<span className={s.statuses}>
												{statuses.map((status) => (
													<span key={status.label} className={s.status} data-tone={status.tone}>
														<span className={s.dot} />
														{status.label}
													</span>
												))}
											</span>
											{!!row.sessions.length && (
												<span className={s.session}>
													<TerminalIcon aria-hidden="true" />
													{row.sessions.join(", ")}
												</span>
											)}
										</span>
										<ExpandMoreIcon className={s.chevron} aria-hidden="true" />
									</button>
									{opened && <Detail held={held} tree={tree} at={data.at} />}
								</div>
							);
						})}
						{!matching.length && (
							<p className={s.empty}>
								{q
									? "No worktrees match this filter."
									: selectedPanel === "active"
										? "No agents are reporting Working."
										: selectedPanel === "review"
											? "No worktrees have a waiting or finished agent."
											: "No worktrees found."}
							</p>
						)}
					</div>
				</section>
			) : (
				!scan.error && <output className={s.empty}>Discovering worktrees…</output>
			)}
		</div>
	);
}

function Detail({ held, tree, at }: { held: Held; tree: Worktree; at: number }) {
	const [tab, setTab] = useState<"git" | "terminal">("git");
	const [git, setGit] = useState<Changes & { scanAt: number }>();
	const [paneChoice, setPane] = useState<string>();
	const [preview, setPreview] = useState<{ id: string; at: number; output: Capture }>();
	const gitAction = useAction(held);
	const readAction = useAction(held);
	const path = tree.path;
	const pane =
		tree.panes.find((pane) => pane.id === paneChoice) ?? tree.panes.find((pane) => pane.status) ?? tree.panes[0];
	const output = preview?.id === pane?.id ? preview?.output : undefined;
	const available = tree.note !== "Bare" && tree.note !== "Missing or stale";
	const autoChanges = useEffectEvent(async (scanAt: number) => {
		const result = await gitAction.overlap((ctx) => held.plain.changes({ path }, ctx));
		if (result.kind === "done") setGit({ ...result.value, scanAt });
	});
	useEffect(() => {
		if (available) void autoChanges(at);
		else setGit(undefined);
	}, [at, available]);
	async function readOutput() {
		if (!pane) return;
		setPreview(undefined);
		const id = pane.id;
		const result = await readAction.run((ctx) => held.plain.capture({ path, pane: id }, ctx));
		if (result.kind === "done") setPreview({ id, at: Date.now(), output: result.value });
	}
	return (
		<section className={s.detail} aria-label="Selected worktree">
			<header className={s.detailHead}>
				<span className={s.eyebrow}>{base(tree.repo)}</span>
				<h2>{tree.branch}</h2>
				<code className={s.path}>{tree.path}</code>
				{tree.note && <span className={s.badge}>{tree.note}</span>}
			</header>
			<fieldset className={s.tabs} aria-label="Worktree inspection">
				<button type="button" aria-pressed={tab === "git"} onClick={() => setTab("git")}>
					Git changes
				</button>
				<button type="button" aria-pressed={tab === "terminal"} onClick={() => setTab("terminal")}>
					Terminal <span className={s.muted}>{tree.panes.length}</span>
				</button>
			</fieldset>
			<div className={s.body}>
				{tab === "git" ? (
					<>
						{gitAction.error && (
							<p role="alert" className={s.notice}>
								{gitAction.error}
							</p>
						)}
						{!available ? (
							<p className={s.muted}>No available Git checkout.</p>
						) : git?.scanAt !== at ? (
							<p className={s.muted}>Reading Git status…</p>
						) : (
							<GitSummary git={git} />
						)}
					</>
				) : pane ? (
					<>
						<div className={s.controls}>
							<select
								aria-label="tmux pane"
								value={pane.id}
								onChange={(e) => {
									setPane(e.target.value);
									setPreview(undefined);
								}}
								disabled={readAction.pending}
							>
								{[...Map.groupBy(tree.panes, (p) => p.id).values()].map((rows) => {
									const first = rows[0];
									return (
										first && (
											<option value={first.id} key={first.id}>
												{rows.map((p) => p.session).join(", ")} / {first.window} ·{" "}
												{first.agent || first.command || "pane"} {first.id}
												{first.status ? ` · ${first.status}` : ""}
											</option>
										)
									);
								})}
							</select>
							<button type="button" disabled={readAction.pending} onClick={() => void readOutput()}>
								{readAction.pending ? "Reading…" : output ? "Refresh output" : "View output"}
							</button>
						</div>
						{pane.title && <p className={s.muted}>{pane.title}</p>}
						{readAction.error && (
							<p role="alert" className={s.notice}>
								{readAction.error}
							</p>
						)}
						{output?.error ? (
							<p role="alert" className={s.notice}>
								{output.error}
							</p>
						) : output ? (
							<>
								<p className={s.muted}>
									Captured {new Date(preview?.at ?? at).toLocaleTimeString()} · last 200 lines at most
									{output.clipped ? " · trimmed to size limit" : ""}
								</p>
								<pre className={s.terminal}>{output.text || "(No output)"}</pre>
							</>
						) : (
							<p className={s.muted}>Recent output is read on demand. It may contain sensitive text.</p>
						)}
					</>
				) : (
					<p className={s.muted}>No live local tmux pane matched this worktree.</p>
				)}
			</div>
		</section>
	);
}

function GitSummary({ git }: { git: Changes }) {
	if (git.error)
		return (
			<p role="alert" className={s.notice}>
				{git.error}
			</p>
		);
	return (
		<>
			<div className={s.summary}>
				{git.total ? (
					<>
						<span>{git.staged} staged</span>
						<span>{git.unstaged} unstaged</span>
						<span>{git.untracked} untracked</span>
						{git.conflicts > 0 && <span>{git.conflicts} conflicts</span>}
					</>
				) : (
					<strong>Clean working tree</strong>
				)}
			</div>
			<p className={s.muted}>
				{git.upstream ? (
					<>
						Upstream <code>{git.upstream}</code>
						{git.ahead !== undefined && (
							<>
								{" "}
								· {git.ahead} ahead · {git.behind} behind
							</>
						)}
					</>
				) : (
					"No upstream configured"
				)}
			</p>
			{!!git.files.length && (
				<div className={s.files}>
					<table>
						<thead>
							<tr>
								<th scope="col">Index</th>
								<th scope="col">Worktree</th>
								<th scope="col">Path</th>
							</tr>
						</thead>
						<tbody>
							{git.files.map((file) => (
								<tr key={file.file}>
									<td>{file.kind === "u" ? "Conflict" : file.index === "." ? "—" : file.index}</td>
									<td>{file.working === "." ? "—" : file.working}</td>
									<td>
										<code>
											{file.before ? `${file.before} → ` : ""}
											{file.file}
										</code>
									</td>
								</tr>
							))}
						</tbody>
					</table>
				</div>
			)}
			{git.total > git.files.length && (
				<p className={s.muted}>
					Showing {git.files.length} of {git.total} entries.
				</p>
			)}
		</>
	);
}
