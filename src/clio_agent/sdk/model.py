"""The earlier name of :mod:`clio.model`: this name and that module are one object."""

import sys

import clio.model

sys.modules[__name__] = clio.model
