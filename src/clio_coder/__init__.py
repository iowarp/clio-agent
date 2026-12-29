"""Standalone CLIO Coding Agent (``clio_coder``) package powered by ``vercel-labs/fx``."""

from clio_coder.fx_packaging import (
    FX_RELEASE_MANIFEST,
    FX_RELEASE_VERSION,
    install_verified_fx_binary,
    resolve_fx_binary,
)
from clio_coder.launcher import CoderLauncher, FxCoderLauncher
from clio_coder.types import VERSION, CoderError, CodingReport, CodingTask, CommandEvidence
from clio_coder.wsl import (
    WslFxProbe,
    probe_wsl_fx,
    provision_wsl_fx,
    windows_to_wsl_path,
    wsl_to_windows_path,
)

__version__ = VERSION

__all__ = [
    "FX_RELEASE_MANIFEST",
    "FX_RELEASE_VERSION",
    "CoderError",
    "CoderLauncher",
    "CodingReport",
    "CodingTask",
    "CommandEvidence",
    "FxCoderLauncher",
    "WslFxProbe",
    "__version__",
    "install_verified_fx_binary",
    "probe_wsl_fx",
    "provision_wsl_fx",
    "resolve_fx_binary",
    "windows_to_wsl_path",
    "wsl_to_windows_path",
]
