"""The earlier name of :mod:`clio.tools`: this name and that module are one object."""

import sys

import clio.tools

sys.modules[__name__] = clio.tools
