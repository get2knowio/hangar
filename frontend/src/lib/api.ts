/* Typed API client + TanStack Query hooks. Response/request types are derived from the
   generated OpenAPI types (src/lib/api-types.ts — `npm run gen:api`), so the FE/BE
   contract stays in lockstep (Constitution VII — no hand-drifted types). */

import {
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import type { components, paths } from "./api-types";
import { type RefreshResult, refreshSettled, summarizeRefresh } from "./freshness";

const BASE = "/api/v1";

type JSONResponse<P extends keyof paths, M extends keyof paths[P]> = paths[P][M] extends {
  responses: { 200: { content: { "application/json": infer R } } };
}
  ? R
  : never;

async function get<T>(path: string, params?: Record<string, string | boolean | undefined>): Promise<T> {
  const qs = params
    ? "?" +
      Object.entries(params)
        .filter(([, v]) => v !== undefined && v !== "")
        .map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`)
        .join("&")
    : "";
  const res = await fetch(`${BASE}${path}${qs}`, {
    headers: { Accept: "application/json" },
    credentials: "include", // send the session cookie (OIDC mode) cross-proxy in dev
  });
  if (!res.ok) {
    const err = new Error(`GET ${path} → ${res.status}`) as Error & { status: number };
    err.status = res.status;
    throw err;
  }
  return res.json() as Promise<T>;
}

async function send<T>(method: string, path: string, body?: unknown): Promise<{ status: number; data: T }> {
  const res = await fetch(`${BASE}${path}`, {
    method,
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "include", // send the session cookie (OIDC mode)
  });
  const data = res.status === 204 ? (undefined as T) : ((await res.json().catch(() => undefined)) as T);
  // Surface server failures: a non-2xx must reject the mutation so onError (not
  // onSuccess) runs — otherwise a 4xx/5xx is silently rendered as a success toast.
  if (!res.ok) {
    const detail =
      data && typeof data === "object" && "detail" in (data as Record<string, unknown>)
        ? String((data as Record<string, unknown>).detail)
        : `${method} ${path} → ${res.status}`;
    const err = new Error(detail) as Error & { status: number; data: T };
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return { status: res.status, data };
}

// ---- Response type aliases (generated) ----
export type Overview = JSONResponse<"/fleet/overview", "get">;
export type Scorecard = JSONResponse<"/fleet/scorecard", "get">;
export type Catalog = JSONResponse<"/catalog", "get">;
export type Policy = JSONResponse<"/policy", "get">;
export type Providers = JSONResponse<"/providers", "get">;
export type ConnectionCard = NonNullable<Providers["connections"]>[number];
export type AppRegistration = NonNullable<Providers["app_registrations"]>[number];
export type ConnectionPath = components["schemas"]["ConnectionPath"];
export type AppPreflight = components["schemas"]["AppPreflight"];
export type AppNameCheck = components["schemas"]["AppNameCheck"];
export type ExistingAppRequest = components["schemas"]["ExistingAppRequest"];
export type ExistingAppResult = components["schemas"]["ExistingAppResult"];
export type RemoveConnectionResult =
  paths["/providers/{connection_id}"]["delete"]["responses"][200]["content"]["application/json"];
export type ConnectionRepos = JSONResponse<"/providers/{connection_id}/repos", "get">;
// The POST /providers request body — derived from the contract, never hand-written.
export type NewConnectionBody = NonNullable<
  paths["/providers"]["post"]["requestBody"]
>["content"]["application/json"];
export type AuditEntry = NonNullable<JSONResponse<"/providers/audit", "get">>[number];
export type RepoDetail = JSONResponse<"/repos/{connection_id}/{repo_id}", "get">;
// One check row from the repo-detail contract — derived, never hand-written (Constitution VII).
export type RepoCheck = NonNullable<
  NonNullable<RepoDetail["check_groups"]>[number]["checks"]
>[number];
export type Health = JSONResponse<"/health", "get">;
export type Me = JSONResponse<"/me", "get">;
// The operator-facing access posture (spec 003) — also the support-export shape.
export type AccessPosture = JSONResponse<"/access", "get">;
export type AccessWarning = AccessPosture["warnings"][number];

// Derived from the generated contract — no hand-drifted types (Constitution VII).
type RemediatePath = paths["/repos/{connection_id}/{repo_id}/checks/{check_id}/remediate"]["post"];
export type RemediationKind = NonNullable<
  RemediatePath["requestBody"]
>["content"]["application/json"]["kind"];
type RemediateOk = RemediatePath["responses"][200]["content"]["application/json"];
export type RemediateResult = RemediateOk & { deep_link_url?: string };

// Spec 009: preview before consent, and "Check with provider" (merge evidence + verification).
export type CorrectionPlan = components["schemas"]["CorrectionPlan"];
export type RemediationRecord = components["schemas"]["RemediationRecord"];
export type ReconcileResult = components["schemas"]["ReconcileResult"];
export type RemediationError = components["schemas"]["RemediationError"];

/** The structured `detail` of a remediation error response, if the server sent one. */
export function remediationError(err: unknown): RemediationError | undefined {
  const data = (err as { data?: { detail?: unknown } } | undefined)?.data;
  const detail = data?.detail;
  return detail && typeof detail === "object" && "code" in detail
    ? (detail as RemediationError)
    : undefined;
}

// ---- Bulk remediation (spec 011): plan → confirm → execute, with durable history ----
export type BulkRun = components["schemas"]["BulkRun"];
export type BulkTarget = components["schemas"]["BulkTarget"];
export type BulkTargetRef = components["schemas"]["BulkTargetRef"];
export type BulkError = components["schemas"]["BulkError"];
export type BulkOutcome = components["schemas"]["BulkOutcome"];
export type BulkExclusionReason = components["schemas"]["BulkExclusionReason"];
export type BulkRunStatus = components["schemas"]["BulkRunStatus"];
export type BulkTargetState = components["schemas"]["BulkTargetState"];
export type BulkRunList = JSONResponse<"/bulk-runs", "get">;
export type BulkAction = "confirm" | "resume" | "retry" | "cancel";

/** The structured `detail` of a bulk error response (code + message), if the server sent one. */
export function bulkError(err: unknown): BulkError | undefined {
  const detail = (err as { data?: { detail?: unknown } } | undefined)?.data?.detail;
  return detail && typeof detail === "object" && "code" in detail ? (detail as BulkError) : undefined;
}

// ---- First-run guidance (spec 014): computed server-side from stored state ----
export type FirstRun = components["schemas"]["FirstRun"];
export type FirstRunStep = components["schemas"]["FirstRunStep"];
export type FirstRunAction = components["schemas"]["FirstRunAction"];

/** A repo-relative docs path (`docs/quickstart.md#anchor`) as a link to the published guide at
    the tag of the running build, so the instructions always match the version in use. */
export function docsUrl(path: string): string {
  return `https://github.com/get2knowio/hangar/blob/v${__APP_VERSION__}/${path}`;
}

// While a first sync is pending the guide re-reads the cached state (no provider call) so the
// result appears when it lands; otherwise it refreshes with the normal invalidations.
const FIRST_RUN_WAITING_POLL_MS = 5_000;

export const useFirstRun = () =>
  useQuery({
    queryKey: ["first-run"],
    queryFn: () => get<FirstRun>("/first-run"),
    refetchInterval: (query) =>
      (query.state.data?.steps ?? []).some((s) => s.state === "waiting") ? FIRST_RUN_WAITING_POLL_MS : false,
  });

// ---- Auth (pre-login probe lives at /auth/info, NOT under /api/v1) ----
// Derived from the generated contract — /auth/info is documented in openapi.yaml.
export type AuthInfo = paths["/auth/info"]["get"]["responses"][200]["content"]["application/json"];

async function authInfo(): Promise<AuthInfo> {
  const res = await fetch("/auth/info", {
    headers: { Accept: "application/json" },
    credentials: "include",
  });
  if (!res.ok) throw new Error(`GET /auth/info → ${res.status}`);
  return res.json() as Promise<AuthInfo>;
}

export const useAuthInfo = () =>
  useQuery({ queryKey: ["auth-info"], queryFn: authInfo, staleTime: 0 });

export async function logout(): Promise<void> {
  await fetch("/auth/logout", { method: "POST", credentials: "include" }).catch(() => undefined);
  window.location.href = "/";
}

// ---- Query hooks ----
export const useHealth = () => useQuery({ queryKey: ["health"], queryFn: () => get<Health>("/health") });
export const useAccess = () =>
  useQuery({ queryKey: ["access"], queryFn: () => get<AccessPosture>("/access") });
export const useMe = () => useQuery({ queryKey: ["me"], queryFn: () => get<Me>("/me") });

export const useOverview = (connection: string) =>
  useQuery({ queryKey: ["overview", connection], queryFn: () => get<Overview>("/fleet/overview", { connection }) });

export const useScorecard = (connection: string, failingOnly: boolean) =>
  useQuery({
    queryKey: ["scorecard", connection, failingOnly],
    queryFn: () => get<Scorecard>("/fleet/scorecard", { connection, failing_only: failingOnly }),
  });

export const useCatalog = () => useQuery({ queryKey: ["catalog"], queryFn: () => get<Catalog>("/catalog") });
export const useProviders = () => useQuery({ queryKey: ["providers"], queryFn: () => get<Providers>("/providers") });
export const useAudit = () =>
  useQuery({ queryKey: ["audit"], queryFn: () => get<AuditEntry[]>("/providers/audit") });
export const useRepoDetail = (connectionId: string | undefined, repoId: string | undefined) =>
  useQuery({
    queryKey: ["repo", connectionId, repoId],
    queryFn: () => get<RepoDetail>(`/repos/${connectionId}/${repoId}`),
    enabled: !!connectionId && !!repoId,
  });

// ---- Mutations ----
export function usePolicyPatch() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (patch: { check_id: string; enabled?: boolean; params?: Record<string, unknown> }) =>
      send<Policy>("PATCH", "/policy", patch),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["catalog"] });
      qc.invalidateQueries({ queryKey: ["score-history"] });
      qc.invalidateQueries({ queryKey: ["repo"] });
      qc.invalidateQueries({ queryKey: ["scorecard"] });
      qc.invalidateQueries({ queryKey: ["overview"] });
    },
  });
}

// ---- Catalog versions & preview checks (issue #263) ----
// A check added to the catalog after the policy was last reviewed is "preview": shown,
// never scored until an operator accepts it — fleet-wide (install / policy scope) or for
// chosen repos (repo scope). Every accept is previewed first: the dry run changes nothing.
export type AcceptanceScope = components["schemas"]["AcceptanceScope"];
export type AcceptanceRequest = components["schemas"]["AcceptanceRequest"];
export type WithdrawRequest = components["schemas"]["WithdrawRequest"];
export type AcceptanceImpact = components["schemas"]["AcceptanceImpact"];
export type AcceptanceResult = components["schemas"]["AcceptanceResult"];
export type ScoreSetEvent = components["schemas"]["ScoreSetEvent"];
export type NewCheck = components["schemas"]["NewCheck"];

// ---- Check applicability (spec 018) ----
// Whether a check applies to a repo is derived from repository facts observed at sync; an
// operator can override it either way, with a reason. Every change is previewed first (a dry
// run that writes nothing) and lands in the score history.
export type TraitFact = components["schemas"]["TraitFact"];
export type CheckApplicability = components["schemas"]["CheckApplicability"];
export type OverrideRequest = components["schemas"]["OverrideRequest"];
export type ClearOverrideRequest = components["schemas"]["ClearOverrideRequest"];
export type OverrideImpact = components["schemas"]["OverrideImpact"];
export type OverrideResult = components["schemas"]["OverrideResult"];

export type RepoRef = components["schemas"]["RepoRef"];

/** A set override (`clear` false) or a clear (`clear` true), as one plan. */
export type OverridePlan =
  | { clear?: false; body: OverrideRequest }
  | { clear: true; body: ClearOverrideRequest };

/** Dry run of setting or clearing an applicability override: changes nothing. */
export function useOverridePreview() {
  return useMutation({
    mutationFn: async (plan: OverridePlan) =>
      (
        await send<OverrideImpact>(
          "POST",
          plan.clear ? "/applicability/overrides/clear/preview" : "/applicability/overrides/preview",
          plan.body,
        )
      ).data,
  });
}

/** Apply an override (or clear one) the operator confirmed after its preview. */
export function useOverride() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (plan: OverridePlan) =>
      (
        await send<OverrideResult>(
          "POST",
          plan.clear ? "/applicability/overrides/clear" : "/applicability/overrides",
          plan.body,
        )
      ).data,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["catalog"] });
      qc.invalidateQueries({ queryKey: ["scorecard"] });
      qc.invalidateQueries({ queryKey: ["overview"] });
      qc.invalidateQueries({ queryKey: ["repo"] });
      qc.invalidateQueries({ queryKey: ["score-history"] });
    },
  });
}

/** Dry run of an accept (or, with `withdraw`, of withdrawing per-repo acceptances). */
export function useAcceptancePreview() {
  return useMutation({
    mutationFn: async (vars: { withdraw?: boolean; body: AcceptanceRequest | WithdrawRequest }) =>
      (
        await send<AcceptanceImpact>(
          "POST",
          vars.withdraw ? "/policy/acceptance/withdraw/preview" : "/policy/acceptance/preview",
          vars.body,
        )
      ).data,
  });
}

/** Apply an accept or a withdrawal the operator confirmed after its preview. */
export function useAcceptance() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (vars: { withdraw?: boolean; body: AcceptanceRequest | WithdrawRequest }) =>
      (
        await send<AcceptanceResult>(
          "POST",
          vars.withdraw ? "/policy/acceptance/withdraw" : "/policy/acceptance",
          vars.body,
        )
      ).data,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["catalog"] });
      qc.invalidateQueries({ queryKey: ["scorecard"] });
      qc.invalidateQueries({ queryKey: ["overview"] });
      qc.invalidateQueries({ queryKey: ["repo"] });
      qc.invalidateQueries({ queryKey: ["score-history"] });
    },
  });
}

export const useScoreHistory = () =>
  useQuery({
    queryKey: ["score-history"],
    queryFn: () => get<{ events: ScoreSetEvent[] }>("/policy/history"),
  });

export function useRemediate(connectionId: string, repoId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (vars: { checkId: string; kind: RemediationKind; planDigest?: string }) => {
      const { status, data } = await send<RemediateResult>(
        "POST",
        `/repos/${connectionId}/${repoId}/checks/${vars.checkId}/remediate`,
        // The digest binds consent to the previewed change (409 plan_changed if it moved).
        vars.planDigest ? { kind: vars.kind, plan_digest: vars.planDigest } : { kind: vars.kind },
      );
      return { ...data, status } as RemediateResult & { status: number };
    },
    onSuccess: () => invalidateFleet(qc, connectionId, repoId),
  });
}

const BULK_ACTIVE: BulkRunStatus[] = ["running", "cancelling"];

export const useBulkRuns = () =>
  useQuery({
    queryKey: ["bulk-runs"],
    queryFn: () => get<BulkRunList>("/bulk-runs"),
    refetchInterval: (q) =>
      q.state.data?.runs?.some((r) => BULK_ACTIVE.includes(r.status)) ? 2000 : false,
  });

/** One run; polled while it executes so progress and the final counts appear on their own. */
export const useBulkRun = (runId: string | null) =>
  useQuery({
    queryKey: ["bulk-run", runId],
    queryFn: () => get<BulkRun>(`/bulk-runs/${runId}`),
    enabled: !!runId,
    refetchInterval: (q) => (q.state.data && BULK_ACTIVE.includes(q.state.data.status) ? 1000 : false),
  });

function invalidateBulk(qc: ReturnType<typeof useQueryClient>) {
  // A run touches many repos and the fleet aggregates + audit; invalidate broadly.
  for (const key of ["bulk-runs", "bulk-run", "repo", "scorecard", "overview", "audit"]) {
    qc.invalidateQueries({ queryKey: [key] });
  }
}

/** Plan a bulk run: previews every in-scope target and freezes the plan. Writes nothing. */
export function usePlanBulk() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (vars: { checkId: string; connectionIds: string[] | null; targets?: BulkTargetRef[] }) =>
      (await send<BulkRun>("POST", `/checks/${vars.checkId}/bulk-plans`, {
        connection_ids: vars.connectionIds,
        ...(vars.targets ? { targets: vars.targets } : {}),
      })).data,
    onSuccess: (run) => {
      qc.setQueryData(["bulk-run", run.id], run);
      qc.invalidateQueries({ queryKey: ["bulk-runs"] });
    },
  });
}

/** Confirm, resume, retry (failed only) or cancel a run. */
export function useBulkAction() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (vars: { runId: string; action: BulkAction }) =>
      (await send<BulkRun>("POST", `/bulk-runs/${vars.runId}/${vars.action}`)).data,
    onSuccess: (run) => {
      qc.setQueryData(["bulk-run", run.id], run);
      invalidateBulk(qc);
    },
  });
}

// Preview the exact change a fix would make (an explicit read of the provider; writes nothing).
export function useRemediationPreview(connectionId: string, repoId: string) {
  return useMutation({
    mutationFn: async (vars: { checkId: string; kind: RemediationKind }) =>
      (
        await send<CorrectionPlan>(
          "GET",
          `/repos/${connectionId}/${repoId}/checks/${vars.checkId}/remediation-preview?kind=${vars.kind}`,
        )
      ).data,
  });
}

// "Check with provider": read the PR / settings from the provider, then verify with a fresh
// read. Never a pass from the click itself (spec 009). Replaces the old local "Mark merged".
export function useReconcile(connectionId: string, repoId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (checkId: string) =>
      (await send<ReconcileResult>("POST", `/repos/${connectionId}/${repoId}/checks/${checkId}/reconcile`))
        .data,
    onSuccess: () => invalidateFleet(qc, connectionId, repoId),
  });
}

export function useAddConnection() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: NewConnectionBody) => send<ConnectionCard>("POST", "/providers", body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["providers"] });
      qc.invalidateQueries({ queryKey: ["overview"] });
      qc.invalidateQueries({ queryKey: ["scorecard"] });
      qc.invalidateQueries({ queryKey: ["access"] }); // stored-credential counts changed
      qc.invalidateQueries({ queryKey: ["first-run"] });
    },
  });
}

// Remove one connection (= one org) via DELETE /providers/{id}. For a GitHub-App connection
// the backend also uninstalls that org's installation on GitHub and, when it's the App's last
// connection, forgets the App and returns a delete-App deep link — all surfaced in the result
// (RemoveConnectionResult). Works for every connection type (App, PAT, reuse, Gitea).
export function useRemoveConnection() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (connectionId: string) =>
      (await send<RemoveConnectionResult>("DELETE", `/providers/${connectionId}`)).data,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["providers"] });
      qc.invalidateQueries({ queryKey: ["overview"] });
      qc.invalidateQueries({ queryKey: ["scorecard"] });
      qc.invalidateQueries({ queryKey: ["audit"] });
      qc.invalidateQueries({ queryKey: ["access"] });
      qc.invalidateQueries({ queryKey: ["first-run"] });
    },
  });
}

// What one-click connect is about to do on a GitHub host (GET /providers/github/app/preflight):
// the App name the manifest will propose and whether GitHub already shows a public App with it.
// An explicit operator action (asked when they choose Connect with GitHub), so a mutation.
export function useAppPreflight() {
  return useMutation({
    mutationFn: ({ baseUrl, name }: { baseUrl: string; name?: string }) =>
      get<AppPreflight>("/providers/github/app/preflight", { base_url: baseUrl, name }),
  });
}

// Adopt a GitHub App that already exists (POST /providers/github/app/existing): Hangar verifies a
// freshly generated private key against GET /app, stores it encrypted and returns the install URL
// to continue on GitHub. The key is write-only; nothing secret comes back.
export function useUseExistingApp() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: ExistingAppRequest) =>
      (await send<ExistingAppResult>("POST", "/providers/github/app/existing", body)).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["providers"] }),
  });
}

// Replace a live connection's credential (spec 003 FR-020) — the recovery for a token the
// provider rejected (spec 013). The response is the card; no secret ever comes back.
export function useReplaceCredential(connectionId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (credential: string) =>
      send<ConnectionCard>("PUT", `/providers/${connectionId}/credential`, { credential }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["providers"] });
      qc.invalidateQueries({ queryKey: ["access"] });
    },
  });
}

// Live list of repos a connection's credential can see, plus the current allowlist. Only
// fetched when a picker is open (enabled), since it makes a real provider call.
export const useConnectionRepos = (connectionId: string | undefined, enabled: boolean) =>
  useQuery({
    queryKey: ["connection-repos", connectionId],
    queryFn: () => get<ConnectionRepos>(`/providers/${connectionId}/repos`),
    enabled: !!connectionId && enabled,
  });

export function useSetConnectionRepos(connectionId: string) {
  const qc = useQueryClient();
  return useMutation({
    // null ⇒ watch all; [] ⇒ watch none; a list scopes the fleet to exactly those repos.
    mutationFn: (repos: string[] | null) =>
      send<ConnectionCard>("PUT", `/providers/${connectionId}/repos`, { repos }),
    onSuccess: () => {
      // Changes the connection's repo set → the cards, the fleet aggregates, and the picker.
      qc.invalidateQueries({ queryKey: ["providers"] });
      qc.invalidateQueries({ queryKey: ["overview"] });
      qc.invalidateQueries({ queryKey: ["scorecard"] });
      qc.invalidateQueries({ queryKey: ["connection-repos", connectionId] });
    },
  });
}

// Manual refresh: trigger an immediate re-interrogation (the backend runs it in the
// background, the same path as the scheduled poll, and returns 202 at once). We poll each
// connection's machine-readable `last_attempt_at` (spec 006: an attempt landing, WHATEVER its
// outcome — polling `last_sync_at` would wait out the cap on every failed sync and then claim
// success) and resolve once every live connection has a new attempt, or at the cap. The
// mutation resolves with what actually happened so the caller reports it honestly
// (Constitution VII: structured fields, never a parsed display string). Demo fixtures are
// never synced from a provider, so they are not waited on.
const REFRESH_POLL_INTERVAL_MS = 800;
const REFRESH_POLL_TRIES = 18; // ~14s ceiling — then refresh anyway so the UI never hangs

type ConnList = NonNullable<Providers["connections"]>;

function attemptsBefore(conns: ConnList | undefined): Map<string, string | null> {
  return new Map((conns ?? []).filter((c) => !c.demo).map((c) => [c.id ?? "", c.last_attempt_at ?? null]));
}

async function pollProvidersUntil(done: (conns: ConnList) => boolean): Promise<ConnList | null> {
  let last: ConnList | null = null;
  for (let i = 0; i < REFRESH_POLL_TRIES; i++) {
    await new Promise((r) => setTimeout(r, REFRESH_POLL_INTERVAL_MS));
    try {
      const fresh = await get<Providers>("/providers");
      last = fresh.connections ?? [];
      if (done(last)) return last;
    } catch {
      return last; // a failing poll: stop waiting and let invalidation surface the error state
    }
  }
  return last;
}

async function currentConnections(qc: ReturnType<typeof useQueryClient>): Promise<ConnList> {
  const cached = qc.getQueryData<Providers>(["providers"])?.connections;
  if (cached) return cached;
  return (await get<Providers>("/providers")).connections ?? [];
}

function invalidateAfterSync(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: ["providers"] });
  qc.invalidateQueries({ queryKey: ["overview"] });
  qc.invalidateQueries({ queryKey: ["scorecard"] });
  qc.invalidateQueries({ queryKey: ["repo"] });
  qc.invalidateQueries({ queryKey: ["audit"] });
  qc.invalidateQueries({ queryKey: ["first-run"] });
}

async function refreshAndObserve(
  qc: ReturnType<typeof useQueryClient>,
  path: string,
  only?: string,
): Promise<RefreshResult> {
  const before = attemptsBefore(await currentConnections(qc));
  await send("POST", path);
  const waitingOn = only === undefined ? before.size : before.has(only) ? 1 : 0;
  const final =
    waitingOn === 0
      ? await currentConnections(qc)
      : await pollProvidersUntil((conns) => refreshSettled(before, conns, only));
  return summarizeRefresh(before, final ?? [], only);
}

export function useSyncConnection() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (connectionId: string) =>
      refreshAndObserve(qc, `/providers/${connectionId}/sync`, connectionId),
    onSuccess: () => invalidateAfterSync(qc),
  });
}

export function useSyncFleet() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => refreshAndObserve(qc, "/providers/sync"),
    onSuccess: () => invalidateAfterSync(qc),
  });
}

function invalidateFleet(qc: ReturnType<typeof useQueryClient>, connectionId: string, repoId: string) {
  // A remediation changes this repo, the fleet aggregates (overview/scorecard), and the
  // audit log. It does NOT change the provider cards (repo counts / sync time), so those
  // are not invalidated.
  qc.invalidateQueries({ queryKey: ["repo", connectionId, repoId] });
  qc.invalidateQueries({ queryKey: ["scorecard"] });
  qc.invalidateQueries({ queryKey: ["overview"] });
  qc.invalidateQueries({ queryKey: ["audit"] });
  qc.invalidateQueries({ queryKey: ["first-run"] });
}

// ---- Agent access (spec 008) — operator management of MCP agent tokens ----
// Types come from the generated contract (components are generated from the server's
// Pydantic models and pinned by test_agent_contract_sync.py).
export type AgentTokenList = components["schemas"]["AgentTokenList"];
export type AgentTokenInfo = components["schemas"]["AgentTokenInfo"];
export type IssuedAgentToken = components["schemas"]["IssuedToken"];
export type IssueAgentTokenBody = components["schemas"]["IssueTokenBody"];
export type RevokedAgentToken = components["schemas"]["RevokedToken"];

export const useAgentTokens = () =>
  useQuery({ queryKey: ["agent-tokens"], queryFn: () => get<AgentTokenList>("/access/agent-tokens") });

export function useIssueAgentToken() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: IssueAgentTokenBody) =>
      (await send<IssuedAgentToken>("POST", "/access/agent-tokens", body)).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["agent-tokens"] }),
  });
}

export function useRevokeAgentToken() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (tokenId: string) =>
      (await send<RevokedAgentToken>("DELETE", `/access/agent-tokens/${encodeURIComponent(tokenId)}`))
        .data,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["agent-tokens"] }),
  });
}

// The agent channel's on/off switch. The server resolves it on every agent request, so the
// state shown here is the one /mcp enforces; switching it also changes which tokens are
// active (suspended while off), the access posture's warnings and the audit log.
export type AgentAccessSetting = components["schemas"]["AgentAccessSetting"];

export const useAgentAccess = () =>
  useQuery({ queryKey: ["agent-access"], queryFn: () => get<AgentAccessSetting>("/access/agent-access") });

// The service token's scope (which connections, whether it may verify). Applied by the server on
// every agent request; the response is the whole agent-access state, so it replaces the cache.
export type ServiceTokenScope = components["schemas"]["ServiceTokenScope"];
export type ServiceTokenScopeUpdate = components["schemas"]["ServiceTokenScopeUpdate"];

export function useSetServiceTokenScope() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: ServiceTokenScopeUpdate) =>
      (await send<AgentAccessSetting>("PUT", "/access/agent-access/service-token", body)).data,
    onSuccess: (data) => {
      qc.setQueryData(["agent-access"], data);
      qc.invalidateQueries({ queryKey: ["agent-access"] });
      qc.invalidateQueries({ queryKey: ["audit"] });
      qc.invalidateQueries({ queryKey: ["access"] });
    },
  });
}

export function useSwitchAgentAccess() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (enabled: boolean) =>
      (await send<AgentAccessSetting>("PUT", "/access/agent-access", { enabled })).data,
    onSuccess: (data) => {
      qc.setQueryData(["agent-access"], data);
      qc.invalidateQueries({ queryKey: ["agent-access"] });
      qc.invalidateQueries({ queryKey: ["agent-tokens"] });
      qc.invalidateQueries({ queryKey: ["audit"] });
      qc.invalidateQueries({ queryKey: ["access"] });
    },
  });
}
