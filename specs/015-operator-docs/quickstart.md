# Quickstart: verifying spec 015

```bash
cd backend
export HANGAR_ACCESS_MODE=disabled
export HANGAR_SECRET_KEY="$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
pytest tests/unit/test_doc_links.py tests/unit/test_settings_trace.py \
       tests/unit/test_check_inventory.py tests/unit/test_catalog_doc_urls.py \
       tests/unit/test_release_ledger.py
cd ..
python scripts/check_links.py                 # offline, exit 0
python scripts/check_links.py --external      # anonymous; prints ok / broken / unavailable
python scripts/release_ledger.py check
python scripts/release_ledger.py check --view docs/release/LEDGER.md
```

Manual: read README top to bottom and answer the five questions in spec US1's Independent
Test; open `docs/operator-guide.md` and confirm each of the 13 prompt topics has a section.

Owner evidence (not runnable here): the fresh-host walkthrough in
`docs/operator-guide.md#fresh-host-walkthrough-second-person-check`, filed as one issue.
