# Quickstart: Verified Remediation

Hermetic proof (no provider account needed):

```bash
cd backend
export HANGAR_ACCESS_MODE=disabled
export HANGAR_SECRET_KEY="$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
pytest tests/unit/test_remediation_content.py \
       tests/integration/test_verified_remediation.py \
       tests/integration/test_remediation_branch_reuse.py \
       tests/integration/test_remediation_pr_first.py tests/integration/test_review_fixes.py
cd ../frontend && npm test -- remediation-control
```

Manual walk-through on a live, writable GitHub connection (owner verification, see the
follow-up issue):

1. Open a repo with a failing `security_md`. Click **Open fix PR**: the preview shows the file,
   diff, branch and side effects. Confirm.
2. In GitHub, check the PR targets the default branch from `hangar/security_md`; the default
   branch is unchanged.
3. Click **Check with provider** while the PR is open → still pending; audit shows `pr_open`.
4. Merge the PR in GitHub. Click **Check with provider** → audit `pr_merged`, then `verified`;
   the finding is a verified pass.
5. Delete `SECURITY.md` on the default branch and wait for a poll → the finding fails and the
   remediation shows "drifted".
6. Audit history shows your identity as the actor on every row.
