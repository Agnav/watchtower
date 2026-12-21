# Repository guidance

- Use `uv` for Python environments, dependencies, commands, and tests.
- Implement features in PRD dependency order. Mark a PRD feature complete only after its acceptance checks pass, and record the verification evidence.
- When a feature is complete, commit its changes in a dedicated commit with a clear, descriptive message. Do not bundle unfinished features into that commit.
- Never push to a remote unless the user explicitly asks for a push in the current conversation.
- Create a new branch for each PRD milestone and implement all features in that milestone on its branch.
- Keep secrets out of source control. Do not commit local environment files or generated virtual environments.
