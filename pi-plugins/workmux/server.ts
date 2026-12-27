import { defineFacet } from "@earendil-works/pi-roam/v1";
import { admitOwner } from "@earendil-works/pi-roam/v1/server";
import { Workmux } from "./contract.ts";
import { capture, changes, scan } from "./inventory.ts";

export default defineFacet((host) => {
	// Terminal text is returned only to an owner on demand and excluded from RPC tracing.
	host.serve(
		Workmux,
		() => ({ scan, changes: (input) => changes(input.path), capture: (input) => capture(input.path, input.pane) }),
		{ admit: admitOwner, untraced: true },
	);
});
