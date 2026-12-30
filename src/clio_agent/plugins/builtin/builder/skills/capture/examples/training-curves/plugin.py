"""A skill that has the agent draw the same chart of a run's log each time."""

from clio import Plugin, Skill


class TrainingCurves(Plugin):
    """Shows how a model trained: loss over steps with the learning rate beneath."""

    skills = [Skill.dir("skills/training-curves")]
