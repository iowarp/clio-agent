"""The earlier name of :mod:`clio.flow`: this name and that module are one object."""

import sys

import clio.flow

sys.modules[__name__] = clio.flow
