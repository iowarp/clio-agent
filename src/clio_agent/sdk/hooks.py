"""The earlier name of :mod:`clio.hooks`: this name and that module are one object."""

import sys

import clio.hooks

sys.modules[__name__] = clio.hooks
