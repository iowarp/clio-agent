"""The earlier name of :mod:`clio.versions`: this name and that module are one object."""

import sys

import clio.versions

sys.modules[__name__] = clio.versions
