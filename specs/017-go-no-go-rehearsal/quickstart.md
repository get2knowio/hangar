# Quickstart: run the go/no-go rehearsal

## In CI

- Every pull request and push to `main` runs **Go/no-go rehearsal** (`.github/workflows/go-no-go.yml`)
  on each claimed platform and uploads `go-no-go-record` (JSON + Markdown, also the job summary).
- The final-digest run: Actions → *Go/no-go rehearsal* → Run workflow, `image` =
  `ghcr.io/get2knowio/hangar@sha256:<candidate index digest>`. It pulls the image anonymously and
  rehearses it unchanged. It publishes nothing.

## Locally (Docker required)

```bash
docker build -f deploy/Dockerfile -t hangar:rehearsal .
mkdir -p gng/linux_amd64
python3 scripts/release/go_no_go.py freeze --image hangar:rehearsal --platform linux/amd64 --out gng/linux_amd64/frozen-inputs.json
scripts/quickstart/run_journey.py --image hangar:rehearsal --report-dir gng/linux_amd64/journey
python3 scripts/release/operator_rehearsal.py --image hangar:rehearsal --platform linux/amd64 --report-dir gng/linux_amd64/operator
python3 scripts/ops/rehearse.py --image hangar:rehearsal --platform linux/amd64 \
  --previous ghcr.io/get2knowio/hangar@sha256:fd57a43e07e796d204d5b181ac712f8260f8ebbe464522b5a62708dc512c9c77 \
  --report-dir gng/linux_amd64/recovery
python3 scripts/release/go_no_go.py record --reports gng --out gng/record --platforms-file deploy/platforms.json
```

## Decide (owner)

```bash
cp docs/release/decision-record.template.toml decision.toml   # fill it in
python3 scripts/release/go_no_go.py promises docs/release/announcement-draft.md
python3 scripts/release/go_no_go.py check-decision decision.toml
# after the owner promotes, before anyone posts:
python3 scripts/release/go_no_go.py verify-public --version X.Y.Z --digest sha256:… --frozen gng/linux_amd64/frozen-inputs.json
```

The full procedure is `docs/release/go-no-go.md`.
