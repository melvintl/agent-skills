.PHONY: help link link-dry-run doctor check run-inbox

help:
	@echo "Setup"
	@echo "  make link          - Symlink skills into each agent's skills directory (idempotent; also run after git pull)"
	@echo "  make link-dry-run  - Preview what link would change"
	@echo "  make doctor        - Report link and dependency status"
	@echo ""
	@echo "Development"
	@echo "  make check         - Lint scripts, validate skills, run tests (what CI runs)"
	@echo ""
	@echo "Screenshot Inbox"
	@echo "  make run-inbox     - Serve Screenshot Inbox on http://127.0.0.1:8877"

link:
	bash bin/link.sh

link-dry-run:
	bash bin/link.sh --dry-run

doctor:
	bash bin/link.sh --doctor

check:
	bash bin/check.sh

run-inbox:
	python3 screenshot-inbox/screenshot_inbox.py
