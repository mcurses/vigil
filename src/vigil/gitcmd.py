"""The one place vigil runs git. A job folder is a folder somebody else's files can sit in: plain files named HEAD,
objects/, refs/ and a config make git take the folder for a bare repository and run the `core.fsmonitor` command that
config names. Every call therefore says, before the subcommand, that a bare repository must be named and not found
by walking, and that no fsmonitor command runs."""
from __future__ import annotations

import subprocess

from vigil import backend

SAFE = ("-c", "safe.bareRepository=explicit", "-c", "core.fsmonitor=false")


def git(root, *args: str, **kw) -> subprocess.CompletedProcess:
    """`git -C root <SAFE> args`, run with subprocess.run(**kw) (capture_output, text, timeout, input, env as given)."""
    return subprocess.run([backend.system_tool("git"), "-C", str(root), *SAFE, *args], **kw)
