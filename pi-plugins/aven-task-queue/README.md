# Aven Task Queue

A reusable **Pi Roam session widget**, not a standalone installable plugin. It groups Aven tasks by project → priority → status, with search, filters, and Ready and Blocked views. `widget.html` is the UI, and `read_aven.py` is its read-only CLI adapter. No task database, task edits, network service, or background polling.

## Open in a session

Use a Pi Roam session whose agent can run Aven and access this checkout. Ask the agent to open a widget from `pi-plugins/aven-task-queue/widget.html` and seed it with the output of:

```sh
python3 pi-plugins/aven-task-queue/read_aven.py --workspace default
```

Run from the repo root, or use absolute paths if the session is in another directory. The adapter requires Python 3 and `aven` on PATH (or pass `--aven /path/to/aven`). The output is a display snapshot of the selected workspace, not something to commit.

For the Pi Roam agent:

1. Run the adapter and parse its stdout as JSON; stop if it exits nonzero. Read `widget.html` and call `pi__html_widgets__widget__make` with name `Aven Task Queue` and the HTML source.
2. Seed the widget with `pi__html_widgets__widget__change_state({ widget, ops: [["s", ["snapshot"], snapshot]] })`, then show it with `pi__things__workspace__open({ thing: widget })`.
3. **Refresh from Aven** sends `{"action":"refresh-aven-task-queue"}` as a widget message to the session's main agent. For this widget's ID and that action, rerun the same adapter command against the same workspace and replace the `snapshot` state key; clear `refreshError` in the same update. If the read fails, leave the previous snapshot in place and set `refreshError` to a timestamp. The widget cannot run the CLI itself.

Widget state holds the most recent display snapshot and is visible to those who can open the widget. Only open it in a session where the task details may be shared. Aven remains authoritative: Ready and Blocked reflect `aven list --ready` and `aven list --blocked`, and the adapter uses only `aven list` and `aven project list`.

## Test

```sh
python3 -B -m unittest discover -s pi-plugins/aven-task-queue
```

The tests use synthetic CLI responses and do not access an Aven workspace.
