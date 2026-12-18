# mypy: ignore-errors
"""Build the synthetic Secrets Service vault the vault tests read.

Run from a checkout of simple-ai-secrets-manager at the commit named in
``ss-vault-v3.json`` (the fixture records it), with its environment:

    uv run python <this file> <out dir> <empty work dir>

Everything in it is made up: a counting master key, made-up folders and values, and
tokens that only exist in this file.
"""

import json
import shutil
import sys
from pathlib import Path

from secrets_service.store import Store  # type: ignore[import-not-found]

out, work = Path(sys.argv[1]), Path(sys.argv[2])
if work.exists():
    shutil.rmtree(work)
work.mkdir(mode=0o700)
KEY = bytes(range(32))
now = [1_800_000_000]
s = Store(work / "vault", master_key=KEY, clock=lambda: now[0])
for folder in ("demo", "demo/child", "infra", "private"):
    s.create_folder(folder)
s.put("demo", "example-service", "synthetic-value-1")
s.put("demo/child", "nested", "synthetic-value-2")
s.put("infra", "backup/password", "synthetic-value-3")
s.put("private", "diary", "synthetic-value-4 ✓")
tokens = {}
tokens["read_demo"] = s.issue(["demo"], "read demo", "read", None)
tokens["rw_all"] = s.issue("*", "everything", "read_write", 24)
tokens["write_infra"] = s.issue(["infra", "demo"], "write two", "write", 1)
tokens["policy"] = s.issue_policy(
    {"private": "none", "infra": "read_write"}, "read", "policy", None
)
tokens["policy_nodefault"] = s.issue_policy({"demo": "read"}, None, "policy no default", 2)
admin = s.issue_admin("admin", None)
tokens["admin"] = admin
now[0] += 10
tokens["child"] = s.issue(["demo"], "issued by admin", "read", 5, manager=admin[1])
tokens["revoked"] = s.issue(["demo"], "revoked one", "read", None)
s.revoke(tokens["revoked"][0])
admin2 = s.issue_admin("admin two", 3)
tokens["admin2"] = admin2
tokens["child2"] = s.issue_policy({"infra": "read"}, None, "policy child", 2, manager=admin2[1])
s.revoke(admin2[0], admin=True)  # also revokes child2
out.mkdir(parents=True, exist_ok=True)
shutil.copy(work / "vault" / "store.sqlite3", out / "ss-vault-v3.sqlite3")
(out / "ss-vault-v3.json").write_text(
    json.dumps(
        {
            "generated_with": "simple-ai-secrets-manager d740f7f",
            "master_key_hex": KEY.hex(),
            "clock": now[0],
            "tokens": {k: {"id": v[0], "token": v[1]} for k, v in tokens.items()},
        },
        indent=2,
    )
    + "\n"
)
