"""Make a test independent of the caller's git configuration.

Import this FIRST in every test that runs git, a hook or a script. A test must
see only the configuration it sets itself: a maintainer who keeps the path of
the private-name list in a global setting, or exports it through
`GIT_CONFIG_COUNT/KEY_n/VALUE_n`, must get the same result as everyone else.

On import it removes every `GIT_*` variable from the environment (a leaked
`GIT_DIR`, `GIT_INDEX_FILE`, `GIT_CONFIG_*` and the rest), points
`GIT_CONFIG_GLOBAL` at an empty file, and sets `GIT_CONFIG_NOSYSTEM=1` and
`GIT_CONFIG_SYSTEM=/dev/null`, so neither the global nor the system file is
read. Child processes inherit the cleaned environment.

It also sets PLUGIN_RELEASE_TAGS_COMPLETE=1 and GITHUB_ACTIONS=true, as CI
has them (the flag holds only on a GitHub Actions runner): a fixture's main and
tags are the ones it built, and most fixtures have no origin to ask. A test of
what a clone does without it (asking origin, "fetch first") removes the flag
for that call.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile

for _name in [name for name in os.environ if name.startswith("GIT_") or name in ("PLUGIN_RELEASE_TAGS_COMPLETE", "GITHUB_ACTIONS")]:
    del os.environ[_name]

_DIR = tempfile.mkdtemp(prefix="engrava-plugins-test-gitconfig-")
atexit.register(shutil.rmtree, _DIR, ignore_errors=True)
_EMPTY = os.path.join(_DIR, "empty-gitconfig")
open(_EMPTY, "w").close()

os.environ["GIT_CONFIG_GLOBAL"] = _EMPTY
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
os.environ["GIT_CONFIG_SYSTEM"] = "/dev/null"
os.environ["PLUGIN_RELEASE_TAGS_COMPLETE"] = "1"
os.environ["GITHUB_ACTIONS"] = "true"
