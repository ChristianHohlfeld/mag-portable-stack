#!/usr/bin/env python3
"""Isolated lifecycle regression tests; no host accounts or VMs are touched."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
AUTH = ROOT / "ops/gitea-ci/bot-auth.sh"

class CleanupTests(unittest.TestCase):
    def run_lock(self, patch="404", lookup="404", listing="[]", admin="true"):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            fake = tmp / "admin-session.sh"
            fake.write_text(r'''
session="$TEST_TMP"
admin=temporary-test-admin
api() {
  case "$1 $2" in
    "PATCH /admin/users/magbot-agent7") api_status="$TEST_PATCH";;
    "GET /user") api_status=200
      printf '{"login":"temporary-test-admin","is_admin":%s}' "$TEST_ADMIN" > "$session/reply";;
    "GET /users/magbot-agent7") api_status="$TEST_LOOKUP";;
    "GET /admin/users?q=magbot-agent7&limit=1") api_status=200
      printf '%s' "$TEST_LIST" > "$session/reply";;
    *) api_status=500;;
  esac
  [[ $api_status == 200 ]]
}
''')
            # Only the test copy bypasses root and sources a fake API session.
            script = AUTH.read_text().replace("$EUID == 0 && ", "").replace(
                "/usr/local/lib/mag-ci/admin-session.sh", str(fake))
            p = tmp / "bot-auth.sh"
            p.write_text(script)
            env = dict(os.environ, TEST_TMP=str(tmp), TEST_PATCH=patch,
                       TEST_LOOKUP=lookup, TEST_LIST=listing, TEST_ADMIN=admin)
            return subprocess.run(["bash", str(p), "lock", "magbot-agent7"],
                                  env=env, capture_output=True, text=True)

    def test_verified_missing_account_is_already_revoked(self):
        r = self.run_lock()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no credential to revoke", r.stderr)

    def test_existing_account_can_be_locked(self):
        self.assertEqual(self.run_lock(patch="200").returncode, 0)

    def test_ambiguity_or_api_failure_never_succeeds(self):
        for kwargs in ({"patch": "403"}, {"patch": "500"}, {"patch": ""},
                       {"lookup": "200"}, {"lookup": "403"},
                       {"listing": '[{"login":"magbot-agent7"}]'},
                       {"listing": "{}"}, {"admin": "false"}):
            with self.subTest(**kwargs):
                self.assertNotEqual(self.run_lock(**kwargs).returncode, 0)

    def run_delete(self, there, broken=""):
        """`there`: what Gitea holds, one path per line; `broken`: a call that fails."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "there").write_text("\n".join(there) + "\n")
            fake = tmp / "admin-session.sh"
            fake.write_text(r'''
session="$TEST_TMP"
admin=temporary-test-admin
api() {
  local path=${2%%\?*}
  if [[ -n $TEST_BROKEN && "$1 $path" == "$TEST_BROKEN" ]]; then api_status=500; return 1; fi
  if [[ $1 == GET && $path == /user ]]; then
    api_status=200; printf '{"login":"temporary-test-admin","is_admin":true}' > "$session/reply"; return 0
  fi
  if [[ $1 == GET && $path == */repos ]]; then
    api_status=200
    { grep "^/repos/bots-agent7/" "$session/there" || :; } | jq -R '{name: sub("^/repos/bots-agent7/"; "")}' | jq -s . > "$session/reply"
    return 0
  fi
  path=${path/#\/admin\/users/\/users}
  if ! grep -Fxq "$path" "$session/there"; then api_status=404; return 1; fi
  api_status=200
  [[ $1 == DELETE ]] || return 0
  if [[ $path == /orgs/* ]] && grep -q "^/repos/${path#/orgs/}/" "$session/there"; then api_status=409; return 1; fi
  grep -Fxv "$path" "$session/there" > "$session/next" || :
  mv "$session/next" "$session/there"
}
''')
            script = AUTH.read_text().replace("$EUID == 0 && ", "").replace(
                "/usr/local/lib/mag-ci/admin-session.sh", str(fake))
            (tmp / "bot-auth.sh").write_text(script)
            env = dict(os.environ, TEST_TMP=str(tmp), TEST_BROKEN=broken)
            r = subprocess.run(["bash", str(tmp / "bot-auth.sh"), "delete", "magbot-agent7"],
                               env=env, capture_output=True, text=True)
            return r, (tmp / "there").read_text().split()

    OTHERS = ["/users/magbot-agent70", "/orgs/bots-agent70", "/repos/bots-agent70/keep", "/users/owner"]
    OWN = ["/users/magbot-agent7", "/orgs/bots-agent7", "/repos/bots-agent7/a", "/repos/bots-agent7/b.c"]

    def test_delete_takes_everything_of_the_account_and_nothing_else(self):
        r, left = self.run_delete(self.OWN + self.OTHERS)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(left, self.OTHERS)
        # Half of it gone already, or all: the same end.
        for there in (["/users/magbot-agent7"], ["/orgs/bots-agent7"], []):
            r, left = self.run_delete(there + self.OTHERS)
            self.assertEqual((r.returncode, left), (0, self.OTHERS), r.stderr)

    def test_a_failing_gitea_is_never_taken_for_deleted(self):
        for broken in ("GET /user", "GET /orgs/bots-agent7", "GET /users/magbot-agent7",
                       "DELETE /repos/bots-agent7/a", "DELETE /orgs/bots-agent7",
                       "DELETE /admin/users/magbot-agent7"):
            with self.subTest(broken=broken):
                r, _ = self.run_delete(self.OWN + self.OTHERS, broken)
                self.assertNotEqual(r.returncode, 0)

if __name__ == "__main__":
    unittest.main()
