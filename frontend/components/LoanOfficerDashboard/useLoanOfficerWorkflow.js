"use client";

import { useState, useCallback, useEffect, useRef, useMemo } from 'react';
import { apiPost, apiGet, apiGetOrThrow, apiSSE, apiWebSocket } from '../../lib/api';
import { agentToStageIdx, WORKFLOW_STAGES } from './constants';
import { SEED_DEMO_APPS, getDemoSeedDetail, isDemoSeed } from '../../lib/data/seedDemoApps';

const MAX_ACTIVITY_EVENTS = 200;

/**
 * Pure helper: derive workflow UI state from the live queue status.
 * Used both when the selected app changes and when the queue WS pushes
 * a status change for the already-selected app.
 */
function deriveWorkflowStateFromStatus(status) {
  if (!status) return { phase: 'preview', stage: 0, hitl: false, approved: false, approvalMode: null };
  if (status === 'review' || status === 'pending_review') {
    return { phase: 'executing', stage: 2, hitl: true, approved: false, approvalMode: null };
  }
  if (status === 'processing') {
    return { phase: 'executing', stage: 0, hitl: false, approved: false, approvalMode: null };
  }
  if (status === 'underwriting') {
    return { phase: 'executing', stage: 1, hitl: false, approved: false, approvalMode: null };
  }
  if (status === 'approved' || status === 'closing' || status === 'funded' || status === 'active') {
    return { phase: 'executing', stage: WORKFLOW_STAGES.length - 1, hitl: false, approved: true, approvalMode: 'auto' };
  }
  if (status === 'declined') {
    return { phase: 'executing', stage: WORKFLOW_STAGES.length - 1, hitl: false, approved: true, approvalMode: 'auto_declined' };
  }
  if (status === 'error' || status === 'hitl_error') {
    return { phase: 'executing', stage: WORKFLOW_STAGES.length - 1, hitl: false, approved: true, approvalMode: 'error' };
  }
  return { phase: 'preview', stage: 0, hitl: false, approved: false, approvalMode: null };
}

function activityFromSseEvent(event, source) {
  const ts = event.timestamp ? new Date(event.timestamp).getTime() : Date.now();
  // Stable dedup key: backend _id if present, else content-hash. SSE backlog
  // and polling-fallback can re-deliver the same event; random-suffixed ids
  // defeat Set dedup, so we key on something deterministic instead.
  const backendId = event._id || event.id || null;
  const dedupKey = backendId
    ? `id:${backendId}`
    : `c:${ts}|${event.type || ''}|${event.agent || ''}|${event.action || ''}|${event.name || ''}|${(event.detail || '').slice(0, 64)}`;
  const base = { id: `${source}-${ts}-${Math.random()}`, _dedupKey: dedupKey, _ts: ts, isLive: source !== 'backlog' };

  if (event.type === 'agent_step') {
    return {
      ...base,
      kind: 'activity',
      agent: event.agent || 'System',
      action: event.action || '',
      detail: event.detail || '',
      isLive: !event.backlog,
    };
  }
  if (event.type === 'node_start') {
    return {
      ...base,
      kind: 'node_start',
      agent: event.agent || event.name || 'node',
      action: 'node_start',
      detail: '',
    };
  }
  if (event.type === 'node_complete') {
    const output = event.output || {};
    const fieldKeys = Object.keys(output).slice(0, 4).join(', ');
    return {
      ...base,
      kind: 'node_complete',
      agent: event.agent || event.name || 'node',
      action: 'node_complete',
      detail: fieldKeys ? `fields: ${fieldKeys}` : '',
      output,
    };
  }
  if (event.type === 'hitl_waiting') {
    return {
      ...base,
      kind: 'hitl',
      agent: 'hitl_gate',
      action: 'hitl_waiting',
      detail: 'Pipeline paused — awaiting officer decision',
    };
  }
  if (event.type === 'complete') {
    return {
      ...base,
      kind: 'complete',
      agent: 'supervisor',
      action: 'pipeline_complete',
      detail: 'Pipeline complete',
    };
  }
  return null;
}

export function useLoanOfficerWorkflow(addToast, active = true) {
  const [selectedApp, setSelectedApp] = useState(null);
  const [workflowPhase, setWorkflowPhase] = useState('idle');
  const [workflowStage, setWorkflowStage] = useState(0);
  const [hitlReached, setHitlReached] = useState(false);
  const [hitlStartTime, setHitlStartTime] = useState(null);
  const [hitlResolutionTime, setHitlResolutionTime] = useState(null);
  const [approved, setApproved] = useState(false);
  const [approvalDetails, setApprovalDetails] = useState(null);
  const [liveAgentOutput, setLiveAgentOutput] = useState({});
  const [activityEvents, setActivityEvents] = useState([]);
  const [streamConnected, setStreamConnected] = useState(false);
  const [streamError, setStreamError] = useState(false);
  const activitySSERef = useRef(null);
  // Version of the latest authoritative queue update. REST reconciliation
  // responses from an older version must not overwrite newer WS/detail data.
  const queueUpdateVersionRef = useRef(0);
  const stageTimestampsRef = useRef({});
  const [stageTimestamps, setStageTimestamps] = useState({});
  // Mirror of workflowStage for synchronous reads inside event handlers so
  // we don't have to do side-effects (setStageTimestamps) inside a setState
  // updater. StrictMode double-invokes updaters; keeping them pure is safer.
  const currentStageRef = useRef(0);
  const executingStartRef = useRef(null);
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [liveApplications, setLiveApplications] = useState([]);
  // Decorative seed apps carry module-load `Date.now()` timestamps, so rendering
  // them into SSR HTML would mismatch the client (React hydration error #418).
  // Merge them only after the component has mounted.
  const [mounted, setMounted] = useState(false);
  useEffect(() => {
    setMounted(true);
  }, []);
  const [selectedAppDetail, setSelectedAppDetail] = useState(null);
  const [portfolioStats, setPortfolioStats] = useState(null);
  const [officer, setOfficer] = useState(null);
  const prevStatsRef = useRef({});

  // Fetch the reviewing loan officer once (seeded singleton). Used for header
  // identity and to attribute HITL decisions.
  useEffect(() => {
    let ignore = false;
    apiGet('/officers/current')
      .then((data) => { if (!ignore && data) setOfficer(data); })
      .catch(() => {});
    return () => { ignore = true; };
  }, []);

  const snapshotReceived = useRef(false);
  const selectedAppRef = useRef(selectedApp);
  selectedAppRef.current = selectedApp;
  const selectedDetailRequestRef = useRef({ applicationId: null, sequence: 0 });
  const decisionStatusRef = useRef({ applicationId: null, status: null });
  const liveApplicationsRef = useRef(liveApplications);
  liveApplicationsRef.current = liveApplications;
  // Keep currentStageRef aligned with the committed state.
  currentStageRef.current = workflowStage;

  // Decorative APP-DEMO-* selection? These have no backend record, so the
  // per-app detail fetch + activity SSE must never fire for them. Module lookup
  // is used instead of a find on `applicationsForDisplay`, which is declared
  // later in the hook (TDZ).
  const isSeedSelection = isDemoSeed(selectedApp);

  const handleMissingSelection = useCallback((applicationId) => {
    if (!applicationId || selectedAppRef.current !== applicationId) return;
    addToast?.({ type: 'warning', title: 'Application Not Found', message: `${applicationId} is no longer available.` });
    setSelectedApp(null);
    setSelectedAppDetail(null);
  }, [addToast]);

  // Refresh both the detail and the queue's operational status for the selected
  // application. Activity events use this as an invalidation signal, so a missed
  // queue-WS change cannot leave the center pane stuck at underwriting.
  const refreshSelectedApplication = useCallback(async (applicationId) => {
    if (!applicationId || selectedAppRef.current !== applicationId || isDemoSeed(applicationId)) return;
    const sequence = selectedDetailRequestRef.current.sequence + 1;
    selectedDetailRequestRef.current = { applicationId, sequence };
    const isCurrentRequest = () => (
      selectedAppRef.current === applicationId
      && selectedDetailRequestRef.current.applicationId === applicationId
      && selectedDetailRequestRef.current.sequence === sequence
    );
    try {
      const detail = await apiGetOrThrow(`/applications/${applicationId}`);
      if (!detail || !isCurrentRequest()) return;
      queueUpdateVersionRef.current += 1;
      setSelectedAppDetail(detail);
      setLiveApplications((prev) => prev.map((item) => (
        item.application_id === applicationId
          ? {
            ...item,
            status: detail.status || item.status,
            updated_at: detail.updated_at || item.updated_at,
            risk_score: detail.risk_score ?? item.risk_score,
            risk_tier: detail.risk_tier ?? item.risk_tier,
            decision_ms: detail.decision_ms ?? item.decision_ms,
          }
          : item
      )));
    } catch (err) {
      if (err?.status === 404 && isCurrentRequest()) handleMissingSelection(applicationId);
    }
  }, [handleMissingSelection]);

  // Advance the stage pointer and record its entry timestamp. All side
  // effects happen outside setState updaters to stay StrictMode-safe.
  const advanceStage = useCallback((stageIdx, markNext = false) => {
    if (stageIdx == null || stageIdx < 0) return;
    const prev = currentStageRef.current;
    const tsMap = stageTimestampsRef.current;
    let changed = false;
    if (stageIdx > prev && tsMap[stageIdx] == null) {
      tsMap[stageIdx] = Date.now();
      changed = true;
    }
    if (markNext && stageIdx >= prev && tsMap[stageIdx + 1] == null) {
      tsMap[stageIdx + 1] = Date.now();
      changed = true;
    }
    if (changed) setStageTimestamps({ ...tsMap });
    if (stageIdx > prev) {
      currentStageRef.current = stageIdx;
      setWorkflowStage(stageIdx);
    }
  }, []);

  // ── Activity event fan-out ─────────────────────────────────────────────
  const appendActivityEvents = useCallback((entries) => {
    if (!entries || entries.length === 0) return;
    setActivityEvents((prev) => {
      // Cap and dedupe by stable content/id key. `id` itself carries a random
      // suffix for React list keys; dedup must use `_dedupKey` instead, else
      // the same backend event re-delivered via backlog + polling fallback
      // renders twice.
      const merged = [...entries, ...prev];
      const seen = new Set();
      const out = [];
      for (const e of merged) {
        const key = e._dedupKey || e.id;
        if (seen.has(key)) continue;
        seen.add(key);
        out.push(e);
        if (out.length >= MAX_ACTIVITY_EVENTS) break;
      }
      return out;
    });
  }, []);

  // Real-time application queue via WebSocket + MongoDB Change Stream, with a
  // permanent REST reconciliation safety net. A successful WS snapshot proves
  // connectivity, not gap-free delivery, so polling must continue afterwards.
  // Gated on `active` to avoid connections when the officer tab is hidden.
  useEffect(() => {
    if (!active) return;

    snapshotReceived.current = false;
    queueUpdateVersionRef.current = 0;
    let pollInterval = null;
    let cancelled = false;
    let requestInFlight = false;
    const reconcileApplications = (apps) => {
      setLiveApplications(apps);
      const selectedId = selectedAppRef.current;
      if (selectedId
        && !isDemoSeed(selectedId)
        && !apps.some((app) => app.application_id === selectedId)) {
        handleMissingSelection(selectedId);
        return;
      }

      // Keep the center-pane detail in step with queue reconciliation, but avoid
      // a detail request on every poll when nothing changed.
      const previous = liveApplicationsRef.current.find((app) => app.application_id === selectedId);
      const current = apps.find((app) => app.application_id === selectedId);
      if (current && (!previous
        || previous.status !== current.status
        || previous.updated_at !== current.updated_at)) {
        refreshSelectedApplication(selectedId);
      }
    };

    const fetchApplications = async () => {
      if (cancelled || requestInFlight) return;
      requestInFlight = true;
      const requestVersion = queueUpdateVersionRef.current;
      try {
        const apps = await apiGet('/applications?limit=0');
        // Do not let a slower REST response overwrite newer WS/detail data.
        if (!cancelled && Array.isArray(apps) && queueUpdateVersionRef.current === requestVersion) {
          reconcileApplications(apps);
        }
      } finally {
        requestInFlight = false;
      }
    };

    fetchApplications();

    const ws = apiWebSocket('/applications/ws', {
      onMessage: (data) => {
        if (data.type === 'snapshot') {
          queueUpdateVersionRef.current += 1;
          snapshotReceived.current = true;
          const apps = data.applications ?? [];
          reconcileApplications(apps);
        } else if (data.type === 'change' && snapshotReceived.current) {
          queueUpdateVersionRef.current += 1;
          const app = data.application;
          if (data.operation === 'delete' && app) {
            const selected = liveApplicationsRef.current.find(
              (item) => item.application_id === selectedAppRef.current,
            );
            setLiveApplications((prev) => prev.filter((item) => (
              (app.application_id && item.application_id !== app.application_id)
              || (app._id && item._id !== app._id)
            )));
            if (app.application_id === selectedAppRef.current || (app._id && selected?._id === app._id)) {
              handleMissingSelection(selectedAppRef.current);
            }
            return;
          }
          if (app) {
            setLiveApplications((prev) => {
              const idx = prev.findIndex((a) => a.application_id === app.application_id);
              if (idx >= 0) {
                const next = [...prev];
                next[idx] = app;
                return next;
              }
              return [app, ...prev];
            });
            if (app.application_id === selectedAppRef.current) {
              refreshSelectedApplication(app.application_id);
            }
          }
        }
      },
    });

    pollInterval = setInterval(fetchApplications, 10000);

    return () => {
      cancelled = true;
      ws.close();
      if (pollInterval) clearInterval(pollInterval);
    };
  }, [active, handleMissingSelection, refreshSelectedApplication]);

  useEffect(() => {
    if (!active) return;
    apiGet('/portfolio/stats').then((data) => {
      if (data) setPortfolioStats(data);
    }).catch(() => {});
  }, [active]);

  useEffect(() => {
    if (!selectedApp) {
      setSelectedAppDetail(null);
      return;
    }
    // Seed selections resolve their detail from the hardcoded module instead
    // of a backend fetch (which would 404 — the records don't exist).
    if (isSeedSelection) {
      setSelectedAppDetail(getDemoSeedDetail(selectedApp));
      return;
    }
    setSelectedAppDetail(null);
    refreshSelectedApplication(selectedApp);
  }, [selectedApp, isSeedSelection, refreshSelectedApplication]);

  // Merge the decorative seed apps ahead of the real queue for display + stats.
  // Kept separate from `liveApplications` so internal selection/WS-matching logic
  // (which only ever deals with real backend IDs) is untouched.
  const applicationsForDisplay = useMemo(
    () => (mounted ? [...SEED_DEMO_APPS, ...liveApplications] : liveApplications),
    [liveApplications, mounted]
  );

  const dashboardStats = useMemo(() => {
    const pendingCount = applicationsForDisplay.filter(
      (a) => ['review', 'pending_review'].includes(a.status)
    ).length;
    const approvedCount = applicationsForDisplay.filter((a) => a.status === 'approved').length;
    const processingCount = applicationsForDisplay.filter((a) => a.status === 'processing' || a.status === 'underwriting').length;

    // Average agentic decision time across apps that report one (seed apps carry
    // `decision_ms`; real apps expose it via `decision_ms` when the pipeline persists it).
    const decisionTimes = applicationsForDisplay
      .map((a) => a.decision_ms)
      .filter((ms) => typeof ms === 'number' && ms > 0);
    const avgDecisionMs = decisionTimes.length
      ? decisionTimes.reduce((sum, ms) => sum + ms, 0) / decisionTimes.length
      : null;

    const prev = prevStatsRef.current;
    const trend = (key, current) => {
      const p = prev[key];
      if (p == null) return '';
      if (current > p) return '\u2191';
      if (current < p) return '\u2193';
      return '';
    };

    const stats = [
      { label: 'Applications', value: String(applicationsForDisplay.length), color: 'var(--mongo)', trend: trend('total', applicationsForDisplay.length) },
      { label: 'Processing', value: String(processingCount), color: 'var(--agent-cyan)', trend: trend('processing', processingCount) },
      { label: 'Approved', value: String(approvedCount), color: 'var(--success)', trend: trend('approved', approvedCount) },
      { label: 'Pending Reviews', value: String(pendingCount), color: 'var(--hitl-amber)', trend: trend('pending', pendingCount) },
    ];

    if (avgDecisionMs != null) {
      stats.push({
        label: 'Avg Decision Time',
        value: `${(avgDecisionMs / 1000).toFixed(1)}s`,
        color: 'var(--tool-blue)',
      });
    }

    if (portfolioStats) {
      if (portfolioStats.total_portfolio_value) {
        stats.push({ label: 'Portfolio Value', value: `$${(portfolioStats.total_portfolio_value / 1_000_000).toFixed(1)}M`, color: 'var(--mongo)' });
      }
      if (portfolioStats.active_loans != null) {
        stats.push({ label: 'Active Loans', value: String(portfolioStats.active_loans), color: 'var(--tool-blue)' });
      }
    }

    return stats;
  }, [applicationsForDisplay, portfolioStats]);

  useEffect(() => {
    const processingCount = applicationsForDisplay.filter((a) => a.status === 'processing' || a.status === 'underwriting').length;
    const approvedCount = applicationsForDisplay.filter((a) => a.status === 'approved').length;
    const pendingCount = applicationsForDisplay.filter((a) => ['review', 'pending_review'].includes(a.status)).length;
    prevStatsRef.current = { total: applicationsForDisplay.length, processing: processingCount, approved: approvedCount, pending: pendingCount };
  }, [applicationsForDisplay]);

  // ── Single persistent activity SSE per selected app ────────────────────
  useEffect(() => {
    // Close any prior stream first
    if (activitySSERef.current) { activitySSERef.current.close(); activitySSERef.current = null; }
    setStreamConnected(false);
    setStreamError(false);

    // Seeds have no backend agent stream — skip (the close + resets above still
    // clear any state from a previously-selected real app).
    if (!selectedApp || isSeedSelection) return;

    const handle = apiSSE(
      `/agent/${selectedApp}/stream`,
      (event) => {
        if (event.type === 'connected') {
          setStreamConnected(true);
          setStreamError(false);
          return;
        }

        const entry = activityFromSseEvent(event, 'activity');
        if (!entry) return;
        appendActivityEvents([entry]);

        // Drive workflow stage from backlog+live events
        const stageIdx = agentToStageIdx(entry.agent);
        if (stageIdx != null) advanceStage(stageIdx);

        if (entry.kind === 'node_complete' && entry.output) {
          setLiveAgentOutput((prev) => ({ ...prev, ...entry.output }));
        }

        // Activity is an invalidation signal, not the decision authority. These
        // events are persisted adjacent to the final status write, so refetch the
        // operational status immediately instead of waiting for the queue WS or
        // the next reconciliation tick. Never infer approval from completion.
        const shouldRefreshDecision = entry.kind === 'activity' && (
          (entry.agent === 'hitl_gate' && entry.action === 'interrupt')
          || entry.action === 'pipeline_complete'
        );
        if (shouldRefreshDecision) refreshSelectedApplication(selectedApp);
      },
      {
        onConnect: () => { setStreamConnected(true); setStreamError(false); },
        onError: () => setStreamError(true),
        onClose: () => { setStreamConnected(false); },
        autoCloseOn: [], // never auto-close; we manage the lifetime per-app
      },
    );

    activitySSERef.current = handle;

    return () => {
      if (handle) handle.close();
      activitySSERef.current = null;
    };
  }, [selectedApp, isSeedSelection, appendActivityEvents, advanceStage, refreshSelectedApplication]);

  // ── Reset everything when selected app changes ─────────────────────────
  useEffect(() => {
    // Clear per-app state first
    decisionStatusRef.current = { applicationId: selectedApp, status: null };
    setWorkflowStage(0);
    currentStageRef.current = 0;
    setHitlReached(false); setHitlStartTime(null); setHitlResolutionTime(null);
    setApproved(false);
    setApprovalDetails(null);
    setLiveAgentOutput({});
    setActivityEvents([]);
    stageTimestampsRef.current = {};
    setStageTimestamps({});

    if (!selectedApp) {
      setWorkflowPhase('idle');
      return;
    }

    // Seeds live in the hardcoded module, not in `liveApplications` (raw state),
    // so resolve their status from the module. Keeps hitlReached/approved phase
    // consistent for the Agent Rail when a seed is selected.
    const queueApp = isSeedSelection
      ? getDemoSeedDetail(selectedApp)
      : liveApplicationsRef.current.find((a) => a.application_id === selectedApp);
    const status = queueApp?.status || 'submitted';
    const derived = deriveWorkflowStateFromStatus(status);

    // "submitted" is the only state that starts in preview; everything else
    // starts in executing so the activity stream has a surface to render into.
    if (status === 'submitted') {
      setWorkflowPhase('preview');
      return;
    }

    setWorkflowPhase(derived.phase);
    setWorkflowStage(derived.stage);
    currentStageRef.current = derived.stage;
    if (derived.hitl) {
      setHitlReached(true);
      setHitlStartTime(Date.now());
    }
    if (derived.approved) {
      setApproved(true);
      setHitlResolutionTime(Date.now());
      setApprovalDetails({ mode: derived.approvalMode });
    }
  }, [selectedApp, isSeedSelection]);

  // ── Phase follows live queue status transitions ────────────────────────
  // When the WS pushes a status change for the already-selected app (e.g.
  // processing → underwriting → review → approved), re-derive phase/stage
  // without blowing away liveAgentOutput or activityEvents.
  const selectedQueueStatus = liveApplications.find((a) => a.application_id === selectedApp)?.status;
  useEffect(() => {
    if (!selectedApp || !selectedQueueStatus) return;
    const derived = deriveWorkflowStateFromStatus(selectedQueueStatus);
    const authoritative = decisionStatusRef.current;
    if (authoritative.applicationId === selectedApp && authoritative.status) {
      const finalStates = ['approved', 'declined', 'error', 'hitl_error'];
      if (finalStates.includes(authoritative.status)) {
        const postApprovalStates = ['closing', 'funded', 'active'];
        const validTransition = selectedQueueStatus === authoritative.status
          || (authoritative.status === 'approved' && postApprovalStates.includes(selectedQueueStatus));
        if (!validTransition) return;
      } else if (authoritative.status === 'review'
        && ['submitted', 'processing', 'underwriting'].includes(selectedQueueStatus)) {
        // A delayed queue event from before invoke() returned must not hide the
        // second HITL that the authoritative response already confirmed.
        return;
      }
    }

    if (selectedQueueStatus === 'submitted') {
      // Don't force "preview" if the user already started the pipeline locally.
      return;
    }

    setWorkflowPhase(derived.phase);
    advanceStage(derived.stage);
    setHitlReached(derived.hitl);
    setApproved(derived.approved);

    if (derived.hitl) {
      setHitlStartTime((prev) => prev || Date.now());
      setHitlResolutionTime(null);
      setApprovalDetails(null);
    } else if (derived.approved) {
      setHitlStartTime(null);
      setHitlResolutionTime((prev) => prev || Date.now());
      setApprovalDetails((prev) => {
        // A decline/error must never retain an earlier approval mode. Approved
        // modified terms retain their officer-reviewed attribution.
        if (derived.approvalMode === 'auto_declined') {
          return prev?.mode === 'declined' ? prev : { mode: 'auto_declined' };
        }
        if (derived.approvalMode !== 'auto') return { mode: derived.approvalMode };
        return ['modified', 'recommended', 'manual'].includes(prev?.mode) ? prev : { mode: 'auto' };
      });
    } else {
      setHitlStartTime(null);
      setHitlResolutionTime(null);
      setApprovalDetails(null);
    }
  }, [selectedApp, selectedQueueStatus, advanceStage]);

  // Elapsed processing timer
  useEffect(() => {
    // Seeds show no live pipeline, so never start a wall-clock timer for them.
    if (workflowPhase !== 'executing' || approved || isSeedSelection) {
      setElapsedSeconds(0);
      executingStartRef.current = null;
      return;
    }
    executingStartRef.current = Date.now();
    const interval = setInterval(() => {
      if (executingStartRef.current) {
        setElapsedSeconds(Math.floor((Date.now() - executingStartRef.current) / 1000));
      }
    }, 1000);
    return () => clearInterval(interval);
  }, [workflowPhase, approved, selectedApp, isSeedSelection]);

  const selectedAppData = liveApplications.find((a) => a.application_id === selectedApp);

  const applyDecisionResponse = useCallback((result, details = {}, applicationId) => {
    if (!result?.status || !applicationId) return false;
    if (selectedAppRef.current !== applicationId) return false;
    if (result.application_id && result.application_id !== applicationId) return false;

    decisionStatusRef.current = { applicationId, status: result.status };
    setSelectedAppDetail((prev) => ({
      ...(prev || {}),
      status: result.status,
      status_detail: result.status_detail || prev?.status_detail,
      ...(result.loan_amount != null ? { loan_amount: result.loan_amount } : {}),
      ...(result.down_payment != null ? { down_payment: result.down_payment } : {}),
      ...(result.interest_rate != null ? { interest_rate: result.interest_rate } : {}),
    }));
    setWorkflowPhase('executing');

    if (result.hitl_pending || result.status === 'review' || result.status === 'pending_review') {
      setApproved(false);
      setApprovalDetails(null);
      setHitlReached(true);
      setHitlStartTime((prev) => prev || Date.now());
      setHitlResolutionTime(null);
      setWorkflowStage(2);
      currentStageRef.current = Math.max(currentStageRef.current, 2);
      return true;
    }

    if (result.status === 'approved') {
      setHitlReached(false);
      setHitlStartTime(null);
      setApproved(true);
      setWorkflowStage(WORKFLOW_STAGES.length - 1);
      currentStageRef.current = WORKFLOW_STAGES.length - 1;
      setHitlResolutionTime(Date.now());
      setApprovalDetails({
        ...details,
        mode: details.mode === 'declined' ? 'recommended' : (details.mode || 'recommended'),
      });
      return true;
    }

    if (result.status === 'declined') {
      setHitlReached(false);
      setHitlStartTime(null);
      setApproved(true);
      setWorkflowStage(WORKFLOW_STAGES.length - 1);
      currentStageRef.current = WORKFLOW_STAGES.length - 1;
      setHitlResolutionTime(Date.now());
      setApprovalDetails({ mode: details.mode === 'modified' ? 'auto_declined' : 'declined' });
      return true;
    }

    if (result.status === 'error' || result.status === 'hitl_error') {
      setHitlReached(false);
      setApproved(true);
      setApprovalDetails({ mode: 'error', statusDetail: result.status_detail });
      setHitlResolutionTime(Date.now());
      return true;
    }

    setApproved(false);
    setApprovalDetails(null);
    setHitlReached(false);
    setHitlStartTime(null);
    setHitlResolutionTime(null);
    setWorkflowStage(0);
    currentStageRef.current = 0;
    return true;
  }, []);

  const handleApprove = useCallback(async (details) => {
    const decisionAppId = selectedApp;
    if (!decisionAppId) return;
    const appName = selectedAppDetail?.borrower_names?.length
      ? selectedAppDetail.borrower_names.join(' & ')
      : selectedAppData?.name || 'Application';

    if (details?.mode === 'modified') {
      addToast({ type: 'info', title: 'Re-underwriting...', message: 'Applying updated terms and running a fresh assessment.' });
      decisionStatusRef.current = { applicationId: decisionAppId, status: 'processing' };
      setLiveAgentOutput({});
      setApproved(false);
      setApprovalDetails(null);
      setHitlReached(false);
      setHitlStartTime(null);
      setHitlResolutionTime(null);
      setWorkflowStage(0);
      currentStageRef.current = 0;
      stageTimestampsRef.current = {};
      setStageTimestamps({});
      const modResult = await apiPost(`/hitl/${decisionAppId}/decision`, {
        action: 'modify_and_continue',
        officer_notes: details.conditions || 'Modified terms',
        officer_id: officer?.officer_id || 'officer-001',
        conditions: details.conditions ? [details.conditions] : [],
        overrides: {
          ...(details.rate ? { rate: parseFloat(details.rate) } : {}),
          ...(details.loanAmount ? { loan_amount: details.loanAmount } : {}),
        },
      });
      if (modResult) {
        const applied = applyDecisionResponse(modResult, details, decisionAppId);
        if (!applied) return modResult;
        if (modResult.hitl_pending || modResult.status === 'review') {
          addToast({
            type: 'warning',
            title: 'Review Still Required',
            message: modResult.status_detail || 'Re-underwriting completed; officer review is still required.',
          });
        } else if (modResult.status === 'approved') {
          addToast({ type: 'success', title: 'Application Approved', message: 'Re-underwriting completed with the modified terms.' });
        } else if (modResult.status === 'declined') {
          addToast({ type: 'warning', title: 'Application Declined', message: modResult.status_detail || 'Re-underwriting resulted in a decline.' });
        } else {
          addToast({ type: 'info', title: 'Re-underwriting', message: 'The pipeline is processing the modified terms.' });
        }
      } else {
        if (selectedAppRef.current !== decisionAppId) return modResult;
        decisionStatusRef.current = { applicationId: decisionAppId, status: 'review' };
        setHitlReached(true);
        setHitlStartTime((prev) => prev || Date.now());
        setWorkflowStage(2);
        currentStageRef.current = 2;
        addToast({ type: 'error', title: 'Modification Failed', message: 'Could not apply modified terms. Please try again.' });
      }
      return modResult;
    }

    const rate = details?.rate || '';
    const suffix = details?.conditions ? ` · Conditions: ${details.conditions}` : '';
    addToast({ type: 'info', title: 'Processing Approval...', message: `Submitting decision for ${appName}.` });

    const result = await apiPost(`/hitl/${decisionAppId}/decision`, {
      action: 'approve',
      officer_notes: details?.conditions || 'Approved after manual review',
      officer_id: officer?.officer_id || 'officer-001',
      conditions: details?.conditions ? [details.conditions] : [],
      // Approve uses the current recommended terms. Changed terms must go
      // through modify_and_continue so they are persisted and re-underwritten.
      overrides: {},
    });

    if (result) {
      const applied = applyDecisionResponse(result, details || { mode: 'recommended' }, decisionAppId);
      if (!applied) return result;
      if (result.status === 'approved') {
        addToast({ type: 'success', title: 'Loan Approved', message: `${rate ? `@ ${rate} ` : ''}for ${appName}.${suffix}` });
      } else if (result.hitl_pending || result.status === 'review') {
        addToast({ type: 'warning', title: 'Review Still Required', message: result.status_detail || 'The application still requires officer review.' });
      } else {
        addToast({ type: 'info', title: 'Decision Submitted', message: result.status_detail || `Current status: ${result.status}` });
      }
    } else {
      addToast({ type: 'error', title: 'Approval Failed', message: 'Could not process approval. Please try again.' });
    }
    return result;
  }, [addToast, selectedApp, selectedAppDetail, selectedAppData, officer, applyDecisionResponse]);

  const handleDecline = useCallback(async () => {
    const decisionAppId = selectedApp;
    const appName = selectedAppDetail?.borrower_names?.length
      ? selectedAppDetail.borrower_names.join(' & ')
      : selectedAppData?.name || 'Application';

    if (decisionAppId) {
      addToast({ type: 'info', title: 'Processing...', message: `Declining ${appName}.` });
      const result = await apiPost(`/hitl/${decisionAppId}/decision`, {
        action: 'decline',
        officer_notes: 'Declined after manual review',
        officer_id: officer?.officer_id || 'officer-001',
        conditions: [],
        overrides: {},
      });

      if (result) {
        const applied = applyDecisionResponse(result, { mode: 'declined' }, decisionAppId);
        if (!applied) return result;
        if (result.status === 'declined') {
          addToast({ type: 'warning', title: 'Application Declined', message: `${appName} — declined after manual review.` });
        } else {
          addToast({ type: 'info', title: 'Decision Submitted', message: result.status_detail || `Current status: ${result.status}` });
        }
      } else {
        addToast({ type: 'error', title: 'Decline Failed', message: 'Could not process decline. Please try again.' });
      }
      return result;
    }
  }, [addToast, selectedApp, selectedAppDetail, selectedAppData, officer, applyDecisionResponse]);

  return {
    selectedApp,
    setSelectedApp,
    workflowPhase,
    workflowStage,
    hitlReached,
    hitlStartTime,
    hitlResolutionTime,
    approved,
    approvalDetails,
    liveAgentOutput,
    elapsedSeconds,
    // Exposed with the decorative seed apps merged in, so the queue + counts look
    // populated. Internal selection/WS logic uses the raw `liveApplications` state.
    liveApplications: applicationsForDisplay,
    selectedAppDetail,
    portfolioStats,
    dashboardStats,
    officer,
    stageTimestamps,
    activityEvents,
    streamConnected,
    streamError,

    handleApprove,
    handleDecline,
  };
}
