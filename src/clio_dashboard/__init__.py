"""CLIO operational telemetry dashboard package.

Self-contained static SPA bundle and thin FastAPI mount helper. Serves the
built dashboard at ``/dashboard`` from any ``clio-agent`` instance (both
personal ``This CLIO`` and Hub ``Organization`` modes).
"""

from clio_dashboard.mount import (
    DASHBOARD_MOUNT_PATH,
    DASHBOARD_ROUTE_NAME,
    dashboard_dist_dir,
    mount_dashboard,
)

__all__ = [
    "DASHBOARD_MOUNT_PATH",
    "DASHBOARD_ROUTE_NAME",
    "dashboard_dist_dir",
    "mount_dashboard",
]
