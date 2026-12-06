"""The earlier name of :mod:`clio.workflow`: this name and that module are one object."""

import sys

import clio.workflow

sys.modules[__name__] = clio.workflow
