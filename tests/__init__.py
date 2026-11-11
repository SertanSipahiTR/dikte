"""Test-wide safety net, applied before anything under test is imported.

Every module resolves its paths at import time - from the XDG variables on
Linux, from APPDATA and LOCALAPPDATA on Windows - so all of them are redirected
here: a test that forgets to ask for a throwaway directory writes into a
temporary one instead of into the real configuration and data of the machine
it runs on. The temp directory is the sandbox's own too: the application's
start sweeps it, and swept with the sandbox's empty ledger, the machine's
own would lose what its ledger spares. The Qt platform is pinned for the
same reason, so that a machine with no display and a CI runner behave the
way a desktop does.
"""

import atexit
import os
import shutil
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_SANDBOX = tempfile.mkdtemp(prefix="dikte-tests-")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SANDBOX, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_SANDBOX, "data")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SANDBOX, "cache")
os.environ["APPDATA"] = os.path.join(_SANDBOX, "roaming")
os.environ["LOCALAPPDATA"] = os.path.join(_SANDBOX, "local")
_TEMP = os.path.join(_SANDBOX, "tmp")
os.makedirs(_TEMP, exist_ok=True)
for _var in ("TEMP", "TMP", "TMPDIR"):
    os.environ[_var] = _TEMP
tempfile.tempdir = _TEMP
atexit.register(shutil.rmtree, _SANDBOX, True)

# The Cloudflare Access token lives in Windows' Credential Manager, which no
# folder above redirects: pointed at a file in the sandbox instead, a test
# that saves one cannot reach the machine's.
os.environ["DIKTE_CREDENTIAL_FILE"] = os.path.join(_SANDBOX, "credentials.json")

# A key sitting in the environment would otherwise reach the code that falls
# back to it, and the tests for "there is no key" would pass only on a machine
# without one. Spelled out rather than read from the settings, because this
# runs before anything under test may be imported; a test in test_config keeps
# the list in step with the providers.
SCRUBBED_KEYS = ("OPENAI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY",
                 "GOOGLE_API_KEY", "ELEVENLABS_API_KEY", "ZAI_API_KEY",
                 "CUSTOM_API_KEY")
for _var in SCRUBBED_KEYS:
    os.environ.pop(_var, None)

# The interface language leaks through module-level state, so the tests fix it
# rather than inherit whatever the developer's locale says. Emptying these is
# not enough to say it: the shipped ui_language is "auto", every Config that
# is loaded resolves it, and outside the variables Windows still knows full
# well what language the machine is in. So one is set rather than removed.
for _var in ("LC_ALL", "LC_MESSAGES"):
    os.environ.pop(_var, None)
os.environ["LANG"] = "en_GB.UTF-8"
