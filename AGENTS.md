# Repository guidance

- Use `uv` for Python environments, dependencies, commands, and tests.
- Use SQLAlchemy 2.0 ORM and expression APIs for application database access; do not add handwritten SQL strings. Keep schema changes in Alembic migrations.
- Implement features in PRD dependency order. Mark a PRD feature complete only after its acceptance checks pass, and record the verification evidence.
- When a feature is complete, commit its changes in a dedicated commit with a clear, descriptive message. Do not bundle unfinished features into that commit.
- Never push to a remote unless the user explicitly asks for a push in the current conversation.
- Never rebase or rewrite branch history unless the user explicitly asks. If a PR's base would include unrelated or unmerged commits, explain the dependency and ask how to proceed; do not rebase to make the PR target the default branch.
- Create a descriptive branch for each PRD milestone and implement all features in that milestone on its branch. Name branches `milestone/m<number>-<short-milestone-goal>`, for example `milestone/m1-local-reliability-demo`.
- Keep secrets out of source control. Do not commit local environment files or generated virtual environments.
