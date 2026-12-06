"""The earlier name of :mod:`clio.agent`: this name and that module are one object."""

import sys

import clio.agent

sys.modules[__name__] = clio.agent
