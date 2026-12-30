"""What makes a ``SKILL.md`` a usable skill: defined in :mod:`clio._rules`, which a script and
the plugin loader share."""

from clio._rules import SKILL_FILE, skill_identity, skill_problem

__all__ = ["SKILL_FILE", "skill_identity", "skill_problem"]
