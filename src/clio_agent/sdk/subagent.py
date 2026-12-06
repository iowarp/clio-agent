"""The earlier name of :mod:`clio.subagent`: this name and that module are one object."""

import sys

import clio.subagent

sys.modules[__name__] = clio.subagent
