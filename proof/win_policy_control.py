"""Hosted-only managed home controls via the installed interpreter."""

import os
import sys
from pathlib import Path

policy = Path.cwd() / "policy.yaml"
policy.write_text(
    "locked:\n  sandbox.enabled: true\ndefaults:\n  debug.level: med\n", encoding="utf-8"
)
os.environ["CLIO_MANAGED_POLICY_PATH"] = str(policy)
os.environ["CLIO_SANDBOX_ENABLED"] = "false"

from clio_agent import conf
from clio_agent.policy import loader

if os.environ.get("PROOF_CHECK_IMPORT"):

    class Unavailable:
        def find_spec(self, fullname, path=None, target=None):
            if fullname == "clio_schemas.policy_profile":
                raise RuntimeError("controlled init failure")

    unavailable = Unavailable()
    sys.meta_path.insert(0, unavailable)
    try:
        conf.resolve(
            "sandbox.enabled", env="CLIO_SANDBOX_ENABLED", default=False, cast=conf.as_bool
        )
    except ImportError as error:
        assert str(error.__cause__) == "controlled init failure"
        print("MANAGED schema initialization failure propagated; no unlocked result")
    else:
        raise AssertionError("schema initialization failure was not propagated")
    finally:
        sys.meta_path.remove(unavailable)

assert conf.resolve("sandbox.enabled", env="CLIO_SANDBOX_ENABLED", default=False, cast=conf.as_bool)
assert conf.resolve("debug.level", env="CLIO_DEBUG", default="low") == "med"
assert loader.active_managed_policy_source_path() == str(policy)
from clio_agent.policy import PolicyFactory, PolicyCompilationError, organization_policy_template

assert issubclass(PolicyCompilationError, ValueError)
profile = organization_policy_template()
policy.write_text(profile.model_dump_json(), encoding="utf-8")
assert loader.reload_managed_policy().locked["sandbox.enabled"] is True
envelope = PolicyFactory.compile(profile)
policy.write_text(envelope.model_dump_json(), encoding="utf-8")
assert loader.reload_managed_policy().locked["sandbox.enabled"] is True
policy.write_text(
    envelope.model_copy(update={"sha256": "0" * 64}).model_dump_json(), encoding="utf-8"
)
assert loader.reload_managed_policy() is None
print(
    "MANAGED controls: locked > env, default, raw profile, compiler exports, valid envelope, invalid digest rejected"
)
