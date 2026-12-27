"""The earlier name of :mod:`clio.plugin`: this name and that module are one object."""

import sys

import clio.plugin

sys.modules[__name__] = clio.plugin
