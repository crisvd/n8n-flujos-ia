# How AI was used in this repository

This project was built in a pair-programming session with an AI assistant (Claude, Anthropic), working from the repository owner's goals; the commit history declares it with `Co-Authored-By` trailers.

**What the AI did:** proposed the design, wrote the bridge, the workflow generator, the tests and the documentation, ran the stack and diagnosed the failures that appeared (activation mode, tags, task-broker port).

**What the owner did:** chose the project and scope (governed n8n flows around two existing repositories), the constraints (zero cost, local Docker, public repository) and reviewed the results.

**How correctness is checked, independently of who wrote the code:** unit tests for the bridge, static tests that encode a workflow security review, and an end-to-end test against the real n8n and bridge, including a failure-injection run. If you are evaluating this repository, read `tests/` and `docs/architecture.md`, and ask the owner to walk through any flow live.
