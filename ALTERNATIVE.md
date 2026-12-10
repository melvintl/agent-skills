# Alternative 2: diagram-led whiteboard

**Idea:** pictures carry the story and text only annotates them. Each risk or decision is a numbered pin on the node it concerns, written once.

**What the reader sees first:** the title and a one-line tagline. Next comes a verdict strip with the pin numbers and the evidence tally. Then a before/after architecture pair, with nodes colored new, changed or removed. Last is a treemap of the diff, colored by role or risk, where clicking a box opens its code. Each chapter is one diagram, a caption of two sentences or fewer, and its pins.

**Words (PR #1, visible prose):** about 940 with UI labels. The spec's own prose is 496 words, plus 287 in node notes. The baseline has about 3,360. Diagrams go from 3 to 6.

**Enforced:** `render` rejects the old prose fields, any chapter without a diagram, and any field over its word budget.

**Trade-offs:** Authoring effort moves into mermaid, and labels must match node text exactly. Notes are invisible to skimmers and in print. Lockfiles dominate a map sized by line count. A design rationale fits only in a pin or a note.

**Output:** `~/.cache/whiteboard/alt-wb-diagram-led/pr-1/` (`index.html`, `screenshot.png`)
