"""CLIO's coding engine subagent, driven over ACP."""

from clio_agent.sdk import CodingEngine

code = CodingEngine(
    "code",
    engine="fx",
    description=(
        "CLIO's coding agent (also reachable as acp). Choose it for any change to the files "
        "of a git repository: fixing a failing test or bug, adding a feature, flag or "
        "refactor, running the build and tests, committing on a branch; your own file tools "
        "do not change files a repository tracks. Works in a git worktree of the workspace "
        "repository (or code.repo_path), or in the folder itself when no repository holds it, "
        "asks the person for approval as this conversation does, and returns a typed "
        "CodeReport with changed files, diff, commits, commands run with exit codes, and "
        "the acceptance checks as stated. Give it a defined task: the goal in task and a "
        "short name, and in code the acceptance checks, context, files and constraints "
        "that matter."
    ),
)
